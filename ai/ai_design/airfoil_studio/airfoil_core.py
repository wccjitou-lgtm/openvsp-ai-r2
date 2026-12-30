# -*- coding: utf-8 -*-
"""翼型几何核心：dat 解析、归一化、PCHIP 表面插值、几何属性、NACA4、
UIUC 翼型库筛选/加载、手工修改（弯度/厚度/后缘缝隙/前缘半径/前后缘襟翼）。

坐标约定：弦长归一化到 x∈[0,1]，y 为弦长分数；前缘 y≈0。
支持 Selig（后缘→上表面→前缘→下表面→后缘）与 Lednicer（上/下表面点数）格式。
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
from .num_utils import PchipInterpolator

AI_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LIBRARY_DIR = Path(os.environ.get("AIRFOIL_LIBRARY_DIR",
                                          AI_ROOT / "assets" / "airfoils_uiuc"))

#: 前缘半径拟合、属性计算等使用的稠密采样
_DENSE_POINTS = 801

_trapezoid = getattr(np, "trapezoid", None) or np.trapz


@dataclass
class GeometryProps:
    """几何属性（弦长归一化后）。"""
    max_thickness: float
    max_thickness_x: float
    max_camber: float
    max_camber_x: float
    le_radius: float
    te_gap: float
    area: float

    def as_dict(self) -> dict[str, float]:
        return {k: round(float(v), 6) for k, v in asdict(self).items()}


def _smoothstep01(t):
    t = np.clip(t, 0.0, 1.0)
    return t * t * t * (t * (t * 6.0 - 15.0) + 10.0)


def _clean_surface(a: np.ndarray) -> np.ndarray:
    a = a[np.argsort(a[:, 0])]
    keep = np.concatenate([[True], np.diff(a[:, 0]) > 1e-9])
    return a[keep]


def le_circle_fit(up: np.ndarray, lo: np.ndarray) -> tuple[float, float, float]:
    """前缘区最小二乘圆拟合（Kasa 法），返回 (半径, 圆心x, 圆心y)。"""
    pts = np.vstack([up, lo]) if len(up) and len(lo) else np.asarray(up)
    pts = pts[np.isfinite(pts).all(axis=1)]
    if len(pts) >= 6:
        sel = pts[pts[:, 0] < 0.02]
        if len(sel) >= 6:
            pts = sel
        elif len(pts) > 12:
            pts = pts[:12]
    else:
        return 0.01, 0.005, 0.0
    x, y = pts[:, 0], pts[:, 1]
    A = np.column_stack([x, y, np.ones(len(x))])
    b = -(x ** 2 + y ** 2)
    try:
        sol, *_ = np.linalg.lstsq(A, b, rcond=None)
        D, E, F = float(sol[0]), float(sol[1]), float(sol[2])
        cx, cy = -D / 2.0, -E / 2.0
        r2 = cx * cx + cy * cy - F
        if not np.isfinite(r2) or r2 <= 0:
            return 0.01, 0.005, 0.0
        return float(np.clip(np.sqrt(r2), 1e-4, 0.2)), float(cx), float(cy)
    except Exception:  # noqa: BLE001
        return 0.01, 0.005, 0.0


def _le_radius(up: np.ndarray, lo: np.ndarray) -> float:
    return le_circle_fit(up, lo)[0]


class Airfoil:
    """归一化翼型：上下表面 PCHIP 插值 + 几何属性。"""

    def __init__(self, x: Any, y: Any, name: str = "airfoil"):
        x = np.asarray(x, dtype=float).ravel()
        y = np.asarray(y, dtype=float).ravel()
        mask = np.isfinite(x) & np.isfinite(y)
        self.x = x[mask]
        self.y = y[mask]
        if len(self.x) < 10:
            raise ValueError("翼型坐标点过少")
        self.name = str(name or "airfoil")
        self._norm()
        self.props = self._compute_props()
        self.max_thickness = self.props.max_thickness
        self.max_thickness_x = self.props.max_thickness_x
        self.max_camber = self.props.max_camber
        self.max_camber_x = self.props.max_camber_x
        self.le_radius = self.props.le_radius
        self.te_gap = self.props.te_gap
        self.area = self.props.area

    # ------------------------------------------------------------------ IO
    @classmethod
    def from_file(cls, path: str | Path, name: str | None = None) -> "Airfoil":
        p = Path(path)
        text = p.read_text(encoding="utf-8", errors="replace")
        return parse_dat_text(text, name=name or p.stem)

    def to_selig_text(self) -> str:
        # Selig 首行必须为纯 ASCII（XFOIL 与 OpenVSP ReadFileAirfoil 不接受非 ASCII）
        raw_name = (self.name or "airfoil").replace("\r", " ").replace("\n", " ")
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in raw_name).strip("_ ") or "airfoil"
        out = [ascii_name]
        out.extend(f"{xi:.6f} {yi:.6f}" for xi, yi in zip(self.x, self.y))
        return "\n".join(out) + "\n"

    def save(self, path: str | Path) -> None:
        Path(path).write_text(self.to_selig_text(), encoding="ascii", errors="replace")

    def to_points(self, digits: int = 6, n_pts: int = 241,
                  smooth: bool = True) -> list[list[float]]:
        """输出坐标；smooth=True 时用 PCHIP 加密（每表面 n_pts 点）。

        襟翼折线需要保留锐利铰链，调用方可传 smooth=False 保留原始折线。
        """
        if smooth and n_pts and int(n_pts) >= 20:
            smooth_af = self.resample(int(n_pts), cosine=True)
            xs, ys = smooth_af.x, smooth_af.y
        else:
            xs, ys = self.x, self.y
        return [[round(float(xi), digits), round(float(yi), digits)]
                for xi, yi in zip(xs, ys)]

    # -------------------------------------------------------------- 归一化
    def _norm(self) -> None:
        x, y = self.x, self.y
        xle, xte = float(np.min(x)), float(np.max(x))
        chord = xte - xle
        if chord <= 0:
            raise ValueError("无效翼型坐标：弦长为 0")
        self.x = (x - xle) / chord
        self.y = y / chord
        self.y = self.y - self.y[int(np.argmin(self.x))]

    def _split_surfaces(self) -> tuple[np.ndarray, np.ndarray]:
        i_le = int(np.argmin(self.x))
        first = _clean_surface(np.column_stack([self.x[:i_le + 1], self.y[:i_le + 1]])[::-1])
        second = _clean_surface(np.column_stack([self.x[i_le:], self.y[i_le:]]))
        if len(first) and len(second) and float(np.mean(first[:, 1])) < float(np.mean(second[:, 1])):
            return second, first
        return first, second

    def surface_interp(self, n_pts: int = 201) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        up, lo = self._split_surfaces()
        xq = np.linspace(0.0, 1.0, max(10, int(n_pts)))
        fu = PchipInterpolator(up[:, 0], up[:, 1])
        fl = PchipInterpolator(lo[:, 0], lo[:, 1])
        return xq, fu(xq), fl(xq)

    def _compute_props(self) -> GeometryProps:
        xq, yu, yl = self.surface_interp(201)
        thick = yu - yl
        cam = 0.5 * (yu + yl)
        it = int(np.argmax(thick))
        ic = int(np.argmax(np.abs(cam)))
        xf, yuf, ylf = self.surface_interp(_DENSE_POINTS)
        r_le = _le_radius(np.column_stack([xf, yuf]), np.column_stack([xf, ylf]))
        te_gap = float(abs(yu[-1] - yl[-1]))
        try:
            area = abs(float(_trapezoid(self.y, self.x)))
        except Exception:  # noqa: BLE001
            area = 0.0
        return GeometryProps(
            max_thickness=float(thick[it]), max_thickness_x=float(xq[it]),
            max_camber=float(cam[ic]), max_camber_x=float(xq[ic]),
            le_radius=float(r_le), te_gap=te_gap, area=float(area))

    def properties(self) -> dict[str, float]:
        return self.props.as_dict()

    def resample(self, n_pts: int = 160, cosine: bool = False) -> "Airfoil":
        n = max(10, int(n_pts))
        if cosine:
            up, lo = self._split_surfaces()
            xq = _cosine_grid(n)
            fu = PchipInterpolator(up[:, 0], up[:, 1])
            fl = PchipInterpolator(lo[:, 0], lo[:, 1])
            yu, yl = fu(xq), fl(xq)
        else:
            xq, yu, yl = self.surface_interp(n)
        x_loop = np.concatenate([xq[::-1], xq[1:]])
        y_loop = np.concatenate([yu[::-1], yl[1:]])
        return Airfoil(x_loop, y_loop, name=self.name)

    def geometry_hash(self) -> str:
        r = self.resample(60)
        v = np.round(np.concatenate([r.x, r.y]), 6).tobytes()
        return hashlib.sha256(v).hexdigest()


# ---------------------------------------------------------------------- dat 解析
def _numeric_pair(line: str) -> tuple[float, float] | None:
    parts = line.replace(",", " ").replace("\t", " ").split()
    if len(parts) < 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def parse_dat_text(text: str, name: str = "") -> Airfoil:
    """解析 Selig / Lednicer 格式 dat 文本，返回归一化 :class:`Airfoil`。"""
    if not text or not text.strip():
        raise ValueError("空 dat 文本")
    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if len(lines) < 3:
        raise ValueError("dat 文本行数过少")
    start = 0
    detected_name = str(name or "").strip()
    first_pair = _numeric_pair(lines[0])
    if first_pair is None:
        if not detected_name:
            detected_name = lines[0][:80]
        start = 1
    # Lednicer：第二行两个整数（支持 35.0 35.0 浮点写法）且和等于其后坐标行数
    counts: tuple[int, int] | None = None
    if start < len(lines):
        parts = lines[start].replace(",", " ").split()
        if len(parts) == 2:
            try:
                f_up, f_lo = float(parts[0]), float(parts[1])
                if abs(f_up - round(f_up)) < 1e-9 and abs(f_lo - round(f_lo)) < 1e-9:
                    n_up, n_lo = int(round(f_up)), int(round(f_lo))
                else:
                    n_up = n_lo = -1
            except ValueError:
                n_up = n_lo = -1
            if n_up >= 3 and n_lo >= 3:
                numeric_after = sum(1 for ln in lines[start + 1:] if _numeric_pair(ln))
                if numeric_after > 10 and n_up + n_lo == numeric_after:
                    counts = (n_up, n_lo)
                    start += 1
    pts = [pair for ln in lines[start:] if (pair := _numeric_pair(ln)) is not None]
    if len(pts) < 10:
        raise ValueError("翼型坐标点过少")
    if counts is not None:
        n_up, n_lo = counts
        up = pts[:n_up]
        lo = pts[n_up:n_up + n_lo]
        if up[0][0] > up[-1][0]:
            up = up[::-1]                 # 统一为 LE→TE
        if lo[0][0] > lo[-1][0]:
            lo = lo[::-1]
        pts = list(reversed(up)) + lo[1:]  # Selig: TE→LE→TE
    arr = np.asarray(pts, dtype=float)
    return Airfoil(arr[:, 0], arr[:, 1], name=detected_name or "airfoil")


# ---------------------------------------------------------------------- NACA4
def naca4(digits: str, n_pts: int = 101) -> Airfoil:
    """生成 NACA 4 位翼型（如 "2412"/"0012"），返回归一化 Airfoil。"""
    s = str(digits or "").strip()
    if not s.isdigit() or len(s) > 4:
        raise ValueError("NACA4 代号应为 3~4 位数字")
    s = s.zfill(4)
    m = int(s[0]) / 100.0
    p = int(s[1]) / 10.0
    t = int(s[2:]) / 100.0
    if t <= 0:
        raise ValueError("NACA4 相对厚度必须大于 0")
    x = _cosine_grid(max(20, int(n_pts)))
    yt = 5.0 * t * (0.2969 * np.sqrt(x) - 0.1260 * x - 0.3516 * x ** 2
                    + 0.2843 * x ** 3 - 0.1036 * x ** 4)
    if m > 1e-9 and p > 1e-9:
        yc = np.where(x < p, m / p ** 2 * (2 * p * x - x ** 2),
                      m / (1 - p) ** 2 * ((1 - 2 * p) + 2 * p * x - x ** 2))
        dyc = np.where(x < p, 2 * m / p ** 2 * (p - x),
                       2 * m / (1 - p) ** 2 * (p - x))
    else:
        yc = np.zeros_like(x)
        dyc = np.zeros_like(x)
    theta = np.arctan(dyc)
    xu = x - yt * np.sin(theta)
    yu = yc + yt * np.cos(theta)
    xl = x + yt * np.sin(theta)
    yl = yc - yt * np.cos(theta)
    x_loop = np.concatenate([xu[::-1], xl[1:]])
    y_loop = np.concatenate([yu[::-1], yl[1:]])
    return Airfoil(x_loop, y_loop, name=f"NACA{s}")


def from_coords(coords: Any, name: str = "airfoil") -> Airfoil:
    """把 [[x,y],...]（或扁平 [x0,y0,x1,y1,...]）转换为归一化 Airfoil。"""
    if isinstance(coords, dict):
        coords = coords.get("coords") or coords.get("points")
    arr = np.asarray(coords, dtype=float)
    if arr.ndim != 2 or arr.shape[0] < 10 or arr.shape[1] < 2:
        raise ValueError("坐标格式无效（需要至少 10 个 [x, y] 点）")
    return Airfoil(arr[:, 0], arr[:, 1], name=name)


# ---------------------------------------------------------------------- 翼型库
#: 家族 key / 中文标签（顺序固定，便于前端稳定展示）
FAMILY_LABELS: dict[str, str] = {
    "naca": "NACA 系列",
    "wortmann_fx": "Wortmann FX",
    "eppler": "Eppler",
    "hq": "HQ 系列",
    "goe": "Göttingen (GOE)",
    "selig_drela_ag": "Selig / Drela / AG",
    "mh": "MH 系列",
    "du_nrel": "Delft / NREL",
    "rotor": "旋翼翼型",
    "other": "其它",
}
FAMILY_ORDER: tuple[str, ...] = tuple(FAMILY_LABELS)

_FAMILY_RULES_CACHE: dict[str, str] = {}
_LIB_CACHE: dict[str, Any] = {
    "dir": None, "mtime": None, "sig": None, "count": 0, "valid_count": 0,
    "invalid_count": 0, "entries": {}, "items": {}, "paths": {},
}
_LIB_CACHE_LOCK = threading.RLock()


def library_dir() -> Path:
    return Path(os.environ.get("AIRFOIL_LIBRARY_DIR", str(DEFAULT_LIBRARY_DIR)))


def _first_line_description(text: str) -> str:
    """dat 首行说明（取前 3 个非空行中的第一行，去掉 BOM/注释符号）。"""
    for ln in (text or "").splitlines()[:3]:
        s = ln.strip().lstrip("\ufeff").strip()
        if not s:
            continue
        s = s.lstrip("#;").strip()
        return s[:300]
    return ""


def classify_family(name: str, description: str = "") -> str:
    """按名称+描述判定 UIUC 翼型家族（固定 key 集合）。"""
    n = str(name or "").lower()
    d = str(description or "").lower()
    if "naca" in n or "naca" in d:
        return "naca"
    if n.startswith("fx") or "wortmann" in d or re.search(r"\bfx\s*\d", d):
        return "wortmann_fx"
    if (n.startswith("goe") or "gotting" in d or "gött" in d
            or "goetting" in d or "göting" in d):
        return "goe"
    if n.startswith("hq"):
        return "hq"
    if n.startswith("mh") or re.search(r"\bmh[\s-]?\d", d):
        return "mh"
    if "eppler" in d or re.match(r"e\d", n):
        return "eppler"
    if (n.startswith(("ag", "sd", "s")) or "selig" in d or "drela" in d):
        return "selig_drela_ag"
    if n.startswith("du") or "nrel" in n or "nrel" in d or "delft" in d \
            or d.startswith("du "):
        return "du_nrel"
    if ("rotor" in n or "rotor" in d or "wind turbine" in d
            or "wind" in d or "propeller" in d):
        return "rotor"
    return "other"


def _is_valid_geometry(props: GeometryProps | None) -> bool:
    if props is None:
        return False
    return bool(0.02 <= props.max_thickness <= 0.45
                and abs(props.max_camber) <= 0.25
                and 0.03 <= props.max_thickness_x <= 0.95
                and 0.0 <= props.le_radius <= 0.10
                and props.te_gap <= 0.08)


def _ensure_library() -> dict[str, Any]:
    """扫描 UIUC 库（一次性读取每个 dat，缓存首行描述/家族/有效性与几何，线程安全且感知 .dat mtime 变化）。"""
    lib = library_dir()
    with _LIB_CACHE_LOCK:
        if not lib.is_dir():
            _LIB_CACHE.update({"dir": str(lib), "mtime": None, "sig": None, "count": 0,
                               "valid_count": 0, "invalid_count": 0,
                               "entries": {}, "items": {}, "paths": {}})
            return _LIB_CACHE
        dat_files = sorted(lib.glob("*.dat"))
        try:
            dir_mtime = lib.stat().st_mtime
        except OSError:
            dir_mtime = None
        h = hashlib.sha256()
        for fp in dat_files:
            try:
                st = fp.stat()
                h.update(f"{fp.name}:{st.st_mtime_ns}:{st.st_size};".encode("utf-8", errors="ignore"))
            except OSError:
                continue
        sig = h.hexdigest()
        if (_LIB_CACHE.get("dir") == str(lib) and _LIB_CACHE.get("sig") == sig
                and _LIB_CACHE.get("entries")):
            return _LIB_CACHE
        entries: dict[str, dict[str, Any]] = {}
        items: dict[str, GeometryProps] = {}
        paths: dict[str, str] = {}
        valid_count = 0
        for fp in dat_files:
            name = fp.stem
            try:
                text = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            description = _first_line_description(text)
            family = classify_family(name, description)
            props: GeometryProps | None = None
            valid = False
            error = ""
            try:
                af = parse_dat_text(text, name=name)
                props = af.props
                valid = _is_valid_geometry(props)
                if not valid:
                    error = "非物理几何（多段翼/损坏/异常厚度）"
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
            entries[name] = {
                "name": name, "path": str(fp), "description": description,
                "family": family, "valid": bool(valid), "props": props,
                "error": error,
            }
            if valid:
                valid_count += 1
                items[name] = props  # type: ignore[assignment]
                paths[name] = str(fp)
        _LIB_CACHE.update({
            "dir": str(lib), "mtime": dir_mtime, "sig": sig, "count": len(entries),
            "valid_count": valid_count, "invalid_count": len(entries) - valid_count,
            "entries": entries, "items": items, "paths": paths,
        })
        return _LIB_CACHE


def _item_payload(entry: dict[str, Any]) -> dict[str, Any]:
    props = entry.get("props")
    pr = props if isinstance(props, GeometryProps) else None
    return {
        "name": entry["name"],
        "description": entry.get("description", ""),
        "family": entry.get("family", "other"),
        "valid": bool(entry.get("valid")),
        "thickness": round(float(pr.max_thickness), 5) if pr else None,
        "camber": round(float(pr.max_camber), 5) if pr else None,
        "thickness_x": round(float(pr.max_thickness_x), 5) if pr else None,
        "camber_x": round(float(pr.max_camber_x), 5) if pr else None,
        "le_radius": round(float(pr.le_radius), 6) if pr else None,
        "error": entry.get("error", "") if not entry.get("valid") else "",
    }


def list_library(thickness_min: float | None = None,
                 thickness_max: float | None = None,
                 camber_min: float | None = None,
                 camber_max: float | None = None,
                 query: str | None = None,
                 sort: str = "thickness",
                 limit: int = 40,
                 offset: int = 0,
                 family: str | None = None,
                 include_invalid: bool = False) -> dict[str, Any]:
    """扫描 UIUC 翼型库并按几何/家族/描述筛选 + 分页。

    返回字段：
    * ``total``/``filtered``：过滤后条目数（旧 ``total`` 语义兼容）；
    * ``library_count``/``valid_count``/``invalid_count``：全库统计；
    * ``families``：固定家族列表（含 count，统计整个库）；
    * ``items``：当前页条目（description/family/valid/几何属性）。
    """
    idx = _ensure_library()
    entries: dict[str, dict[str, Any]] = idx.get("entries", {})
    q = str(query or "").strip().lower()
    fam = str(family or "").strip().lower() or None
    matched: list[dict[str, Any]] = []
    for entry in entries.values():
        if not include_invalid and not entry.get("valid"):
            continue
        if fam and entry.get("family") != fam:
            continue
        if q:
            hay = (str(entry.get("name", "")) + " "
                   + str(entry.get("description", ""))).lower()
            if q not in hay:
                continue
        props = entry.get("props")
        if thickness_min is not None or thickness_max is not None \
                or camber_min is not None or camber_max is not None:
            if not isinstance(props, GeometryProps):
                continue
            if thickness_min is not None and props.max_thickness < float(thickness_min):
                continue
            if thickness_max is not None and props.max_thickness > float(thickness_max):
                continue
            if camber_min is not None and props.max_camber < float(camber_min):
                continue
            if camber_max is not None and props.max_camber > float(camber_max):
                continue
        matched.append(entry)
    key = str(sort or "thickness").strip().lower()
    if key == "name":
        matched.sort(key=lambda e: str(e["name"]).lower())
    elif key == "le_radius":
        matched.sort(key=lambda e: (-(e["props"].le_radius if isinstance(e.get("props"), GeometryProps) else -1.0),
                                    str(e["name"]).lower()))
    elif key == "camber":
        matched.sort(key=lambda e: (-abs(e["props"].max_camber if isinstance(e.get("props"), GeometryProps) else -1.0),
                                    str(e["name"]).lower()))
    else:  # thickness（旧默认）+ 未知排序回退
        matched.sort(key=lambda e: (-(e["props"].max_thickness if isinstance(e.get("props"), GeometryProps) else -1.0),
                                    str(e["name"]).lower()))
    filtered = len(matched)
    try:
        lim = max(1, min(2000, int(limit)))
    except (TypeError, ValueError):
        lim = 40
    try:
        off = max(0, int(offset))
    except (TypeError, ValueError):
        off = 0
    page = matched[off:off + lim]
    families: list[dict[str, Any]] = []
    for fam_key in FAMILY_ORDER:
        count = sum(1 for e in entries.values() if e.get("family") == fam_key)
        families.append({"key": fam_key, "label": FAMILY_LABELS[fam_key],
                         "count": count})
    return {
        "total": filtered,
        "filtered": filtered,
        "library_count": int(idx.get("count", len(entries))),
        "valid_count": int(idx.get("valid_count", 0)),
        "invalid_count": int(idx.get("invalid_count", 0)),
        "offset": off,
        "limit": lim,
        "items": [_item_payload(e) for e in page],
        "families": families,
    }


def load_library_airfoil(name: str) -> Airfoil:
    """按名称加载库翼型；拒绝路径穿越/无效几何，且只允许 valid 翼型。"""
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("非法翼型名称（禁止路径穿越）")
    base = Path(raw).name
    if base != raw or base.lower().endswith(".dat"):
        base = Path(base).stem
    idx = _ensure_library()
    entries = idx.get("entries", {})
    entry = entries.get(base)
    if entry is None:
        for key, value in entries.items():
            if key.lower() == base.lower():
                entry = value
                break
    if entry is None:
        raise FileNotFoundError(f"翼型库中未找到: {base}")
    if not entry.get("valid"):
        reason = entry.get("error") or "非物理几何"
        raise ValueError(f"翼型 {base} 无效（不可加载）: {reason}")
    return Airfoil.from_file(entry["path"], name=Path(entry["path"]).stem)


# ---------------------------------------------------------------------- 手工修改
def _cosine_grid(n: int) -> np.ndarray:
    return 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, max(10, int(n))))


def _loop_from_surfaces(up: np.ndarray, lo: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    up, lo = _clean_surface(np.asarray(up, float)), _clean_surface(np.asarray(lo, float))
    x_loop = np.concatenate([up[:, 0][::-1], lo[:, 0][1:]])
    y_loop = np.concatenate([up[:, 1][::-1], lo[:, 1][1:]])
    return x_loop, y_loop


def _param(params: Any, key: str, default: Any = 0.0) -> Any:
    if params is None:
        return default
    if isinstance(params, dict):
        return params.get(key, default)
    return getattr(params, key, default)


def _num_param(params: Any, key: str, default: float = 0.0) -> float:
    try:
        v = float(_param(params, key, default))
    except (TypeError, ValueError):
        return float(default)
    return v if math.isfinite(v) else float(default)


def _bool_param(params: Any, key: str, default: bool = False) -> bool:
    v = _param(params, key, default)
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "on", "yes") if v is not None else default


def _warp_peak(x: np.ndarray, x_old: float, x_new: float) -> np.ndarray:
    x_old = float(np.clip(x_old, 0.03, 0.97))
    x_new = float(np.clip(x_new, 0.03, 0.97))
    if abs(x_new - x_old) < 1e-6:
        return np.array(x, copy=True)
    return PchipInterpolator([0.0, x_new, 1.0], [0.0, x_old, 1.0])(x)


def _adjust_camber_thickness(xq: np.ndarray, yu: np.ndarray, yl: np.ndarray,
                             params: Any) -> tuple[np.ndarray, np.ndarray]:
    c = 0.5 * (yu + yl)
    t = 0.5 * (yu - yl)
    ic = int(np.argmax(np.abs(c)))
    it = int(np.argmax(t))
    c_pk, t_pk = float(c[ic]), float(t[it])
    camber_delta = _num_param(params, "camber_delta")
    camber_x_delta = _num_param(params, "camber_x_delta")
    thickness_delta = _num_param(params, "thickness_delta")
    thickness_x_delta = _num_param(params, "thickness_x_delta")
    if abs(camber_delta) > 1e-9 or abs(camber_x_delta) > 1e-9:
        if abs(c_pk) > 1e-5:
            shape = c / c_pk
        else:
            bump = 4.0 * xq * (1.0 - xq)
            shape = bump / max(bump.max(), 1e-9)
            c_pk = 0.0
        amp = c_pk + camber_delta
        w = _warp_peak(xq, xq[ic], xq[ic] + camber_x_delta)
        c = amp * np.interp(w, xq, shape)
    if abs(thickness_delta) > 1e-9 or abs(thickness_x_delta) > 1e-9:
        shape_t = t / max(t_pk, 1e-9)
        amp_t = max(t_pk + thickness_delta / 2.0, 0.002)
        w = _warp_peak(xq, xq[it], xq[it] + thickness_x_delta)
        t = amp_t * np.interp(w, xq, shape_t)
    return c + t, c - t


def _apply_te_gap(xq: np.ndarray, yu: np.ndarray, yl: np.ndarray,
                  gap: float) -> tuple[np.ndarray, np.ndarray]:
    g0 = float(yu[-1] - yl[-1])
    d = 0.5 * (float(gap) - g0)
    w = _smoothstep01((xq - 0.45) / 0.55)
    return yu + d * w, yl - d * w


def _apply_le_radius(xq: np.ndarray, yu: np.ndarray, yl: np.ndarray,
                     ratio: float, blend: float):
    if abs(ratio - 1.0) < 1e-3 or blend <= 0.005:
        return (np.column_stack([xq, yu]), np.column_stack([xq, yl]))
    r_old, cx, cy = le_circle_fit(np.column_stack([xq, yu]),
                                  np.column_stack([xq, yl]))
    if r_old <= 1e-6:
        return (np.column_stack([xq, yu]), np.column_stack([xq, yl]))

    def scale(pts: np.ndarray) -> np.ndarray:
        w = _smoothstep01((blend - pts[:, 0]) / max(blend, 1e-9))
        k = 1.0 + (ratio - 1.0) * w
        out = pts.copy()
        out[:, 0] = cx + (pts[:, 0] - cx) * k
        out[:, 1] = cy + (pts[:, 1] - cy) * k
        return out

    return scale(np.column_stack([xq, yu])), scale(np.column_stack([xq, yl]))


def _apply_flap(xu, yu, xl, yl, angle_deg: float, hinge_x: float, le_side: bool,
                *, already_ordered: bool = False):
    """绕公共铰链轴刚性偏转，弯折处保留上下表面各自的折线铰链点。

    上下表面必须围绕同一个铰链轴旋转，否则前缘襟翼旋转时上/下表面
    分别绕不同高度的点转动，前缘圆弧会被撕开/扭曲。
    ``already_ordered=True`` 时保留弧长顺序（双襟翼场景禁止按 x 重排打乱旋转后的前缘）。
    """
    hinge_x = float(np.clip(float(hinge_x), 0.02, 0.98))
    xu = np.asarray(xu, dtype=float); yu = np.asarray(yu, dtype=float)
    xl = np.asarray(xl, dtype=float); yl = np.asarray(yl, dtype=float)

    def _interp_y_at_hinge(xs: np.ndarray, ys: np.ndarray) -> float:
        if not already_ordered:
            order = np.argsort(xs)
            return float(np.interp(hinge_x, xs[order], ys[order]))
        # 弧长顺序下直接寻找跨越 hinge_x 的线段插值（避开已偏转前缘可能出现的非单调 x）
        for i in range(len(xs) - 1, 0, -1) if not le_side else range(1, len(xs)):
            x0, x1 = float(xs[i - 1]), float(xs[i])
            if (x0 <= hinge_x <= x1) or (x1 <= hinge_x <= x0):
                if abs(x1 - x0) < 1e-12:
                    return 0.5 * (float(ys[i - 1]) + float(ys[i]))
                t = (hinge_x - x0) / (x1 - x0)
                return float(ys[i - 1]) + t * (float(ys[i]) - float(ys[i - 1]))
        idx = int(np.argmin(np.abs(xs - hinge_x)))
        return float(ys[idx])

    pivot_y = 0.5 * (_interp_y_at_hinge(xu, yu) + _interp_y_at_hinge(xl, yl))
    th_full = np.radians(angle_deg if le_side else -angle_deg)
    ct, st = np.cos(th_full), np.sin(th_full)

    def _seg_intersect(p1, p2, p3, p4):
        x1, y1 = p1; x2, y2 = p2
        x3, y3 = p3; x4, y4 = p4
        denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
        if abs(denom) < 1e-14:
            return None
        t = ((x1 - x3) * (y3 - y4) - (y1 - y3) * (x3 - x4)) / denom
        u = ((x1 - x3) * (y1 - y2) - (y1 - y3) * (x1 - x2)) / denom
        if -1e-9 <= t <= 1.0 + 1e-9 and -1e-9 <= u <= 1.0 + 1e-9:
            return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
        return None

    def _join_no_fold(fixed_pts, rot_pts, compressed: bool, *, rot_moves_left: bool = True):
        """连接固定段（末尾为铰链点）与旋转段（首点为铰链点）；受压侧裁剪到交点消除自交折返。"""
        if not fixed_pts or not rot_pts or not compressed:
            return fixed_pts + rot_pts
        for i in range(len(fixed_pts) - 2, -1, -1):
            p1, p2 = fixed_pts[i], fixed_pts[i + 1]
            for j in range(len(rot_pts) - 1):
                p3, p4 = rot_pts[j], rot_pts[j + 1]
                hit = _seg_intersect(p1, p2, p3, p4)
                if hit is not None:
                    left_keep = [pt for pt in fixed_pts[:i + 1] if (pt[0] - hit[0]) ** 2 + (pt[1] - hit[1]) ** 2 > 1e-16]
                    right_keep = [pt for pt in rot_pts[j + 1:] if (pt[0] - hit[0]) ** 2 + (pt[1] - hit[1]) ** 2 > 1e-16]
                    return left_keep + [hit] + right_keep
        x_cut = rot_pts[0][0]
        if rot_moves_left:
            keep_fixed = [pt for pt in fixed_pts if pt[0] < x_cut - 1e-9]
        else:
            keep_fixed = [pt for pt in fixed_pts if pt[0] > x_cut + 1e-9]
        return keep_fixed + rot_pts

    def process(xs, ys):
        xs = np.asarray(xs, dtype=float); ys = np.asarray(ys, dtype=float)
        if not already_ordered:
            order = np.argsort(xs)
            xs, ys = xs[order], ys[order]
        eps = 1e-9
        y_cut = _interp_y_at_hinge(xs, ys)

        if not already_ordered:
            left_pts = list(zip(xs[xs < hinge_x - eps], ys[xs < hinge_x - eps]))
            right_pts = list(zip(xs[xs > hinge_x + eps], ys[xs > hinge_x + eps]))
        else:
            # 按弧长从后缘回扫（le_side=False）或前缘正扫（le_side=True）切分，绝不破坏已偏转段顺序
            split_idx = len(xs)
            if not le_side:
                for i in range(len(xs) - 1, -1, -1):
                    if xs[i] <= hinge_x + eps:
                        split_idx = i + 1
                        break
                left_pts = [(float(xs[i]), float(ys[i])) for i in range(split_idx) if xs[i] < hinge_x - eps or i < split_idx - 1]
                right_pts = [(float(xs[i]), float(ys[i])) for i in range(split_idx, len(xs)) if xs[i] > hinge_x + eps]
            else:
                for i in range(len(xs)):
                    if xs[i] >= hinge_x - eps:
                        split_idx = i
                        break
                left_pts = [(float(xs[i]), float(ys[i])) for i in range(split_idx) if xs[i] < hinge_x - eps]
                right_pts = [(float(xs[i]), float(ys[i])) for i in range(split_idx, len(xs)) if xs[i] > hinge_x + eps]

        def rot_point(x, y):
            dx, dy = x - hinge_x, y - pivot_y
            return (hinge_x + dx * ct - dy * st,
                    pivot_y + dx * st + dy * ct)

        hx_rot, hy_rot = rot_point(hinge_x, y_cut)
        if le_side:
            rot_pts = [rot_point(xi, yi) for xi, yi in left_pts] + [(hx_rot, hy_rot)]
            fixed_pts = [(hinge_x, y_cut)] + right_pts
            compressed = hx_rot > hinge_x + 1e-9
            joined = (rot_pts + fixed_pts) if not compressed else (
                _join_no_fold(list(reversed(fixed_pts)), list(reversed(rot_pts)), True, rot_moves_left=False)[::-1]
            )
        else:
            fixed_pts = left_pts + [(hinge_x, y_cut)]
            rot_pts = [(hx_rot, hy_rot)] + [rot_point(xi, yi) for xi, yi in right_pts]
            compressed = hx_rot < hinge_x - 1e-9
            joined = _join_no_fold(fixed_pts, rot_pts, compressed, rot_moves_left=True)
        return (np.asarray([p[0] for p in joined], dtype=float),
                np.asarray([p[1] for p in joined], dtype=float))

    xu2, yu2 = process(xu, yu)
    xl2, yl2 = process(xl, yl)
    return xu2, yu2, xl2, yl2

def _cosine_resample(af: Airfoil, n: int) -> Airfoil:
    xs, yu, yl = af.surface_interp(2 * max(10, n))
    xq = _cosine_grid(n)
    fu = PchipInterpolator(xs, yu)
    fl = PchipInterpolator(xs, yl)
    up = np.column_stack([xq, fu(xq)])
    lo = np.column_stack([xq, fl(xq)])
    x_loop, y_loop = _loop_from_surfaces(up, lo)
    return Airfoil(x_loop, y_loop, name=af.name)


def modify_airfoil(af: Any, params: Any = None, n_pts: int = 201) -> Airfoil:
    """按参数修改翼型（弯度/厚度增量+移峰、后缘缝隙、前缘半径、前后缘襟翼），
    输出余弦加密坐标与新几何属性。af 可为 Airfoil / [[x,y]] / {"coords":...}。"""
    if isinstance(af, dict):
        af = from_coords(af, name=str(af.get("name") or "airfoil"))
    elif isinstance(af, (list, tuple)):
        af = from_coords(af)
    if not isinstance(af, Airfoil):
        raise TypeError("modify_airfoil 需要 Airfoil 对象或坐标数组")
    name = f"{af.name}_mod"
    n = max(60, int(n_pts))
    xq, yu, yl = af.surface_interp(n)
    yu, yl = _adjust_camber_thickness(xq, yu, yl, params)
    if _bool_param(params, "te_gap_enabled", False):
        yu, yl = _apply_te_gap(xq, yu, yl, _num_param(params, "te_gap", 0.005))
    xu, xl = xq, xq
    if _bool_param(params, "le_radius_enabled", False):
        up, lo = _apply_le_radius(xq, yu, yl, _num_param(params, "le_ratio", 1.2),
                                  _num_param(params, "le_blend", 0.08))
        mid = Airfoil(*_loop_from_surfaces(up, lo), name=name)
        xq, yu, yl = mid.surface_interp(n)
        xu, xl = xq, xq
    flap_applied = False
    if _bool_param(params, "le_flap_enabled", False):
        angle = _num_param(params, "le_flap_angle")
        if abs(angle) > 1e-6:
            xu, yu, xl, yl = _apply_flap(xu, yu, xl, yl, angle,
                                         _num_param(params, "le_hinge_x", 0.15), True)
            flap_applied = True
    if _bool_param(params, "te_flap_enabled", False):
        angle = _num_param(params, "te_flap_angle")
        if abs(angle) > 1e-6:
            xu, yu, xl, yl = _apply_flap(xu, yu, xl, yl, angle,
                                         _num_param(params, "te_hinge_x", 0.75), False,
                                         already_ordered=flap_applied)
            flap_applied = True
    if flap_applied:
        # 襟翼段是刚体旋转，不能再按 x 排序（前缘襟翼旋转后 x 可能非单调，
        # 排序会把前缘曲线打乱）。直接按上下表面原始弧长顺序闭合。
        x_loop = np.concatenate([np.asarray(xu)[::-1], np.asarray(xl)[1:]])
        y_loop = np.concatenate([np.asarray(yu)[::-1], np.asarray(yl)[1:]])
        res = Airfoil(x_loop, y_loop, name=name)
        res.has_flap = True
        return res
    x_loop, y_loop = _loop_from_surfaces(np.column_stack([xu, yu]),
                                         np.column_stack([xl, yl]))
    result = Airfoil(x_loop, y_loop, name=name)
    # 无襟翼时继续使用余弦 PCHIP 加密
    return _cosine_resample(result, n)


__all__ = [
    "AI_ROOT",
    "FAMILY_LABELS",
    "FAMILY_ORDER",
    "classify_family",
    "DEFAULT_LIBRARY_DIR",
    "GeometryProps",
    "Airfoil",
    "parse_dat_text",
    "from_coords",
    "naca4",
    "list_library",
    "load_library_airfoil",
    "library_dir",
    "modify_airfoil",
    "le_circle_fit",
]
