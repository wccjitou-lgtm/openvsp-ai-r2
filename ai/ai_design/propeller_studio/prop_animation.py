# -*- coding: utf-8 -*-
"""螺旋桨 3D 旋转与 BEMT 螺旋尾迹高保真动画渲染引擎（OpenVSP AI R2）。

支持双数据源无缝输出 MP4 + GIF + PNG 帧序列 + 封面 PNG + 原生播放器二进制帧包（全离线本地生成）：
1. **VSPAERO `.lod` 高保真载荷模式**：直接解析 VSPAERO 非定常旋翼输出 ``model.lod``、``model.bem`` 与 ``model.groups``，
   重构闭合三维翼型厚度桨叶与三维流线桨毂整流锥，按无粘合力系数 ``|CFi|``（或 ``|Cl|``）连续光滑着色并叠加 Blinn-Phong 高光与收缩螺旋尾迹；
2. **参数化快速动画模式**：按 ``prop_profiles`` + ``shape_design``（完整 14 项滑块含厚度比）+ 单桨/共轴对转构型
   生成闭合三维翼型弯刀桨叶、流线整流鼻锥/共轴套轴/尾锥及三维空间深度交织的叶尖涡带与毂涡，2x 超采样抗锯齿输出无缝循环动画。
"""
from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .. import PRODUCT_VERSION
from . import bemt_presizer, prop_profiles, shape_design, vspaero_parser

COLORMAP: list[tuple[float, tuple[int, int, int]]] = [
    (0.00, (30, 64, 218)),
    (0.24, (6, 182, 238)),
    (0.50, (16, 198, 126)),
    (0.76, (245, 188, 24)),
    (1.00, (220, 38, 68)),
]

WAKE_REVS = 2.05
WAKE_PTS_PER_REV = 36
WAKE_SHRINK = 0.20
WAKE_VIS_AXIAL_SCALE = 2.05


def _norm(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else v


def _camera_basis(yaw_deg: float = 136.0, elev_deg: float = 23.0) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """返回正交相机基 (right, up, forward, view_dir)。

    默认采用迎风 3/4 俯视等轴视角（yaw=136°, elev=23°，相机位于上游 -X 前侧方）：
    三维流线整流鼻锥与桨叶吸力面朝向观察者，螺旋收缩尾迹自然向后下方（+X）流淌，互不遮挡。
    """
    y = math.radians(yaw_deg)
    e = math.radians(elev_deg)
    cam_dir = _norm(np.array([math.cos(e) * math.cos(y), math.cos(e) * math.sin(y), math.sin(e)], dtype=float))
    fwd = -cam_dir  # 从相机指向场景原点（depth = arr @ fwd 越大离相机越远）
    world_up = np.array([0.0, 0.0, 1.0], dtype=float)
    if abs(float(np.dot(fwd, world_up))) > 0.99:
        world_up = np.array([0.0, 1.0, 0.0], dtype=float)
    right = _norm(np.cross(fwd, world_up))
    up = _norm(np.cross(right, fwd))
    return right, up, fwd, cam_dir


def _project(
    pts: np.ndarray,
    basis: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
    scale: float,
    center: tuple[float, float],
    ref_len: float,
) -> tuple[np.ndarray, np.ndarray]:
    """带柔和近大远小正透视的三维投影（depth 越大离相机越远）。"""
    arr = np.asarray(pts, dtype=float).reshape(-1, 3)
    right, up, fwd, _cam_dir = basis
    sx = arr @ right
    sy = -(arr @ up)
    depth = arr @ fwd
    cam_dist = max(1e-3, 4.4 * ref_len)
    persp = cam_dist / np.maximum(0.38 * cam_dist, cam_dist + depth * 0.30)
    p2 = np.stack([sx * persp * scale + center[0], sy * persp * scale + center[1]], axis=1)
    return p2, depth


def _cl_color(val: float, vmin: float, vmax: float) -> tuple[int, int, int]:
    t = 0.5 if vmax <= vmin + 1e-9 else max(0.0, min(1.0, (float(val) - vmin) / (vmax - vmin)))
    for i in range(len(COLORMAP) - 1):
        t0, c0 = COLORMAP[i]
        t1, c1 = COLORMAP[i + 1]
        if t <= t1 or i == len(COLORMAP) - 2:
            u = 0.0 if t1 <= t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
            return (
                int(round(c0[0] + (c1[0] - c0[0]) * u)),
                int(round(c0[1] + (c1[1] - c0[1]) * u)),
                int(round(c0[2] + (c1[2] - c0[2]) * u)),
            )
    return COLORMAP[-1][1]


def _blinn_phong_color(
    base_rgb: tuple[int, int, int],
    normal: np.ndarray,
    sun_dir: np.ndarray,
    half_vec: np.ndarray,
    shininess: float = 26.0,
    spec_strength: float = 0.30,
) -> tuple[int, int, int]:
    diff = max(0.0, float(np.dot(normal, sun_dir)))
    hemi = 0.5 + 0.5 * float(normal[2])
    spec = (max(0.0, float(np.dot(normal, half_vec))) ** shininess) * spec_strength if shininess > 0 else 0.0
    lit = 0.34 + 0.22 * hemi + 0.52 * diff
    r = max(0, min(255, int(round(base_rgb[0] * lit + 255.0 * spec))))
    g = max(0, min(255, int(round(base_rgb[1] * lit + 252.0 * spec))))
    b = max(0, min(255, int(round(base_rgb[2] * lit + 255.0 * spec))))
    return (r, g, b)


def _get_font(size: int):
    for name in ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def _find_ffmpeg() -> str | None:
    hit = shutil.which("ffmpeg")
    if hit:
        return hit
    ai_root = Path(__file__).resolve().parents[2]
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    vend = ai_root / "vendor" / "ffmpeg" / exe_name
    if vend.is_file():
        return str(vend)
    winget_root = Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
    if winget_root.is_dir():
        for pattern in ("*FFmpeg*/*/bin/ffmpeg.exe", "*FFmpeg*/bin/ffmpeg.exe"):
            for cand in winget_root.glob(pattern):
                if cand.is_file():
                    return str(cand)
    return None


def _wake_helix(
    tip_pos: np.ndarray,
    tip_r: float,
    rpm: float,
    v_axial: float,
    spin_sign: float = 1.0,
    axial_dir: np.ndarray | None = None,
    revs: float = WAKE_REVS,
) -> np.ndarray:
    omega = 2.0 * math.pi * max(rpm, 60.0) / 60.0
    n = max(16, int(round(revs * WAKE_PTS_PER_REV)))
    t_tot = revs * (2.0 * math.pi / omega)
    tip = np.asarray(tip_pos, dtype=float)
    az0 = math.atan2(tip[2], tip[1])
    r0 = max(1e-4, float(tip_r))
    ax = _norm(np.array([1.0, 0.0, 0.0], dtype=float) if axial_dir is None else np.asarray(axial_dir, dtype=float))
    u = np.linspace(0.0, 1.0, n + 1)
    t = t_tot * u
    ang = az0 - spin_sign * omega * t
    # BEMT 指数型滑流收缩包络 r(u) = R * ((1 - shrink) + shrink * exp(-3.4 * u))
    r = r0 * ((1.0 - WAKE_SHRINK) + WAKE_SHRINK * np.exp(-3.4 * u))
    pts = np.stack([np.full_like(u, tip[0]), r * np.cos(ang), r * np.sin(ang)], axis=1) + np.outer(v_axial * t, ax)
    return pts


def _parse_lod_steps(
    work_dir: Path,
    diameter_m: float,
) -> tuple[list[dict[str, Any]], list[tuple[float, float]], str, list[dict[str, Any]]]:
    """解析真实 VSPAERO model.lod、model.bem 与 model.groups，返回 (steps, twist_sections, load_label, rotor_groups)。"""
    radius = max(0.02, 0.5 * diameter_m)
    sections: list[tuple[float, float]] = []
    feather_deg = 0.0
    bem = work_dir / "model.bem"
    if bem.is_file():
        in_table = False
        for ln in bem.read_text(encoding="utf-8", errors="replace").splitlines():
            s = ln.strip()
            low = s.lower()
            if not in_table and low.startswith("feather"):
                try:
                    feather_deg = float(s.split(":", 1)[1].strip())
                except (ValueError, IndexError):
                    pass
                continue
            if s.startswith("Radius/R"):
                in_table = True
                continue
            if not in_table or not s or s.startswith("#") or s.startswith("..."):
                continue
            parts = [p.strip() for p in s.split(",")]
            if len(parts) >= 3:
                try:
                    rf = float(parts[0])
                    tw = float(parts[2]) + feather_deg
                    if 0.0 <= rf <= 1.2:
                        sections.append((rf, tw))
                except ValueError:
                    continue

    rotor_groups: list[dict[str, Any]] = []
    groups_file = work_dir / "model.groups"
    if groups_file.is_file():
        try:
            ginfo = vspaero_parser.parse_groups(groups_file)
            all_grps = [g for g in (ginfo.get("groups") or []) if isinstance(g, dict)]
            rot_only = [g for g in all_grps if g.get("GeometryIsARotor") in (1, 1.0)]
            chosen = rot_only if rot_only else all_grps
            for idx_g, g in enumerate(chosen):
                ovec = g.get("OVec") or [0.0, 0.0, 0.0]
                x_off = float(ovec[0]) if len(ovec) >= 1 else 0.0
                omega_g = float(g.get("Omega") if g.get("Omega") is not None else (1.0 if idx_g == 0 else -1.0))
                rotor_groups.append({
                    "index": idx_g,
                    "name": str(g.get("GroupName") or g.get("_name") or f"Rotor{idx_g + 1}"),
                    "x_off": x_off,
                    "spin_dir": 1.0 if omega_g >= 0.0 else -1.0,
                    "omega": omega_g,
                })
        except Exception:
            rotor_groups = []

    lod = work_dir / "model.lod"
    if not lod.is_file():
        return [], sections, "|CFi|", rotor_groups

    lines = lod.read_text(encoding="utf-8", errors="replace").splitlines()
    hdr_idx = None
    for i, ln in enumerate(lines):
        if ln.strip().startswith("Time ") and "VortexSheet" in ln:
            hdr_idx = i
            break
    if hdr_idx is None:
        return [], sections, "|CFi|", rotor_groups

    header = lines[hdr_idx].split()
    col = {name: i for i, name in enumerate(header)}
    if "Cxi" in col:
        load_label = "|CFi|"
    elif "Cx" in col:
        load_label = "|CF|"
    else:
        load_label = "|Cl|"

    def _f(parts: list[str], key: str, default: float = 0.0) -> float:
        idx = col.get(key)
        if idx is None or idx >= len(parts):
            return default
        try:
            v = float(parts[idx])
            return v if math.isfinite(v) else default
        except ValueError:
            return default

    steps_map: dict[float, dict[int, list[dict[str, Any]]]] = {}
    for ln in lines[hdr_idx + 1:]:
        parts = ln.split()
        if len(parts) < len(header):
            continue
        try:
            t = round(float(parts[0]), 9)
            sheet = int(float(parts[col["VortexSheet"]]))
            vort = int(float(parts[col["TrailVort"]]))
        except (ValueError, KeyError):
            continue
        x = _f(parts, "Xavg")
        y = _f(parts, "Yavg")
        z = _f(parts, "Zavg")
        r = math.hypot(y, z)
        # 提取无符号无粘合力系数 |CFi|（避免 Cxi 过零时乘符号造成跳变不连续）
        if "Cxi" in col:
            cxi = _f(parts, "Cxi")
            cyi = _f(parts, "Cyi")
            czi = _f(parts, "Czi")
            cl_sec = math.sqrt(cxi * cxi + cyi * cyi + czi * czi)
        elif "Cx" in col:
            cx_v = _f(parts, "Cx")
            cy_v = _f(parts, "Cy")
            cz_v = _f(parts, "Cz")
            cl_sec = math.sqrt(cx_v * cx_v + cy_v * cy_v + cz_v * cz_v)
        else:
            cl_sec = abs(_f(parts, "Cl"))
        steps_map.setdefault(t, {}).setdefault(sheet, []).append({
            "x": x, "y": y, "z": z,
            "r_m": r,
            "r_frac": r / radius,
            "chord_m": max(1e-4, _f(parts, "Chord", radius * 0.08)),
            "cl": cl_sec,
            "panel": vort,
        })

    steps: list[dict[str, Any]] = []
    for t in sorted(steps_map.keys()):
        smap = steps_map[t]
        blades = []
        az0 = 0.0
        for sh_id in sorted(smap.keys()):
            panels = sorted(smap[sh_id], key=lambda p: p["panel"])
            if len(panels) >= 2:
                if rotor_groups:
                    mean_x = sum(p["x"] for p in panels) / len(panels)
                    grp = min(rotor_groups, key=lambda g: abs(mean_x - g["x_off"]))
                    sdir = grp["spin_dir"]
                    gx = grp["x_off"]
                else:
                    sdir = 1.0
                    gx = 0.0
                for p in panels:
                    p["spin_dir"] = sdir
                    p["x_off"] = gx
                blades.append(panels)
                if len(blades) == 1:
                    tip = max(panels, key=lambda p: p["r_m"])
                    az0 = math.degrees(math.atan2(tip["z"], tip["y"])) % 360.0
        if blades:
            steps.append({"time_s": t, "azimuth_deg": az0, "blades": blades})
    return steps, sections, load_label, rotor_groups


def _interp_twist(sections: list[tuple[float, float]], rf: float, default_beta34: float) -> float:
    if not sections:
        return default_beta34 + 16.0 * (0.75 - max(0.18, rf))
    arr = sorted(sections)
    if rf <= arr[0][0]:
        return arr[0][1]
    for (r0, t0), (r1, t1) in zip(arr, arr[1:]):
        if r0 <= rf <= r1:
            u = (rf - r0) / max(1e-9, r1 - r0)
            return t0 + u * (t1 - t0)
    return arr[-1][1]


def _build_parametric_steps(
    spec: dict[str, Any],
    bemt_eval: dict[str, Any] | None,
    n_frames: int = 36,
) -> tuple[list[dict[str, Any]], list[tuple[float, float]]]:
    """按参数化桨型 + 14 项滑块 + 共轴构型生成 360° 无缝旋转高密径向站位序列。"""
    diam = max(0.05, float(spec.get("diameter_m") or 0.508))
    radius = 0.5 * diam
    blades_n = max(2, min(12, int(spec.get("blade_count") or 4)))
    pitch = max(0.02, float(spec.get("pitch_m") or 0.3048))
    ptype = prop_profiles.normalize_prop_type(spec.get("prop_type") or "electric")
    coaxial = str(spec.get("rotor_config") or "single").lower() == "coaxial"
    coax_dx = max(0.02, float(spec.get("coaxial_spacing_m") or 0.15))
    rpm = max(100.0, float(spec.get("rpm") or 3500.0))
    beta34 = math.degrees(math.atan(pitch / max(2.0 * math.pi * 0.75 * radius, 1e-6)))

    sh = shape_design.shape_digest(spec.get("shape"))
    applied = shape_design.apply_shape(ptype, sh)
    chord_eval = shape_design.make_pchip_evaluator(applied["chord_curve"])
    twist_eval = shape_design.make_pchip_evaluator(applied["twist_curve"])
    thick_eval = shape_design.make_pchip_evaluator(applied["toc_curve"])
    rake_eval = shape_design.make_pchip_evaluator(applied["rake_curve"])
    sweep_eval = shape_design.make_pchip_evaluator(applied["sweep_curve"])
    skew_eval = shape_design.make_pchip_evaluator(applied["skew_curve"])
    precone_rad = math.radians(float(applied.get("precone_deg") or 0.0))

    # 高密径向站位（28 站位，含叶根过渡段与椭圆圆滑叶尖，消除分段色带）
    r_grid = np.concatenate([
        np.array([0.145, 0.168, 0.192], dtype=float),
        np.linspace(0.22, 0.90, 20, dtype=float),
        np.array([0.928, 0.952, 0.972, 0.988, 1.00], dtype=float),
    ])
    sections = [(float(rf), float(beta34 + twist_eval(max(0.20, float(rf))))) for rf in r_grid]

    # 预计算与 BEMT 一致的展向无量纲气动载荷（按当地速度、扭转、入流角与 Prandtl 叶尖损失计算 |CFi|）
    alt_m = float(spec["altitude_m"]) if spec.get("altitude_m") is not None else 500.0
    vinf = float((spec.get("advanced") or {}).get("vinf_ms", spec.get("vinf_ms", 0.0)) or 0.0)
    from . import air as _air
    rho = float((bemt_eval or {}).get("rho_kgm3") or _air.atmosphere(alt_m)["rho"])
    t_ref = float(bemt_eval["thrust_n"]) if (isinstance(bemt_eval, dict) and bemt_eval.get("thrust_n") is not None) else 0.0
    area_ref = math.pi * radius * radius * (2.0 if coaxial else 1.0)
    v_i_ref = math.sqrt(max(0.05, t_ref) / max(1e-6, 2.0 * rho * area_ref)) if t_ref > 0 else 0.0
    omega = 2.0 * math.pi * rpm / 60.0
    aero_cfg = bemt_presizer._TYPE_AERO.get(ptype, bemt_presizer._TYPE_AERO["electric"])
    alpha0_rad = math.radians(aero_cfg["alpha0_deg"])
    cl_alpha = aero_cfg["cl_alpha"]

    radial_geom: list[dict[str, float]] = []
    for rf in r_grid:
        rf_f = float(rf)
        rf_q = max(0.20, rf_f)
        r_m = rf_f * radius
        ch = max(0.003, float(chord_eval(rf_q)) * radius)
        if rf_f < 0.20:
            s_sh = (rf_f - 0.145) / 0.055
            ch = (0.048 * radius) * (1.0 - s_sh) + ch * s_sh
        if rf_f > 0.91:
            ut = (rf_f - 0.91) / 0.09
            ch *= math.sqrt(max(0.06, 1.0 - 0.94 * ut * ut))

        tc_val = float(thick_eval(rf_q))
        if rf_f < 0.20:
            s_sh = (rf_f - 0.145) / 0.055
            tc_val = 0.52 * (1.0 - s_sh) + tc_val * s_sh

        rk_raw = float(rake_eval(rf_q)) * radius * (rf_f / rf_q)
        # 将叶根 Rake 限制在桨毂夹持环范围 [-0.048R, +0.052R] 内，防止桨根悬空
        if rf_f <= 0.22:
            rk_clamped = max(-0.048 * radius, min(0.052 * radius, rk_raw))
            root_blend = max(0.0, (rf_f - 0.145) / (0.22 - 0.145))
            rk = rk_clamped * (1.0 - root_blend) + rk_raw * root_blend
        else:
            rk = rk_raw
        sw_mag = float(sweep_eval(rf_q)) * radius
        sk_mag = math.radians(float(skew_eval(rf_q)))

        beta_rad = math.radians(max(2.0, min(72.0, beta34 + float(twist_eval(rf_q)))))
        va = vinf + v_i_ref
        vt = max(omega * r_m, 1e-3)
        phi = math.atan2(va, vt)
        f_tip = 0.5 * blades_n * max(0.0, 1.0 - min(rf_f, 0.999)) / max(rf_f * max(math.sin(phi), 0.03), 1e-4)
        prandtl_f = max(0.12, (2.0 / math.pi) * math.acos(min(1.0, max(1e-4, math.exp(-min(f_tip, 20.0))))))
        cl_raw = cl_alpha * ((beta_rad - phi) - alpha0_rad)
        if cl_raw > 1.35:
            cl_loc = max(0.65, 1.35 - 0.3 * (cl_raw - 1.35))
        elif cl_raw < -0.8:
            cl_loc = max(-1.0, -0.8 - 0.2 * (-0.8 - cl_raw))
        else:
            cl_loc = cl_raw
        w_ratio = math.hypot(va, vt) / max(omega * radius, 1e-3)
        # 展示量：BEMT 当地无粘载荷系数幅值（含 Prandtl 叶尖损失与动压比），非负且与真实载荷趋势一致
        load_val = abs(cl_loc) * prandtl_f * (w_ratio ** 2) * (0.45 + 0.55 * min(1.0, max(0.0, (rf_f - 0.14) / 0.12)))
        radial_geom.append({
            "rf_f": rf_f, "r_m": r_m, "ch": ch, "tc": tc_val,
            "rk": rk, "sw_mag": sw_mag, "sk_mag": sk_mag, "load_val": load_val,
        })

    steps: list[dict[str, Any]] = []
    period_s = 60.0 / rpm
    for fi in range(n_frames):
        az_deg = 360.0 * fi / n_frames
        az_rad = math.radians(az_deg)
        frame_blades: list[list[dict[str, Any]]] = []

        rotors = [(0.0, 1.0, 0.0)]
        if coaxial:
            rotors.append((coax_dx, -1.0, math.pi / blades_n))

        for x_off, spin_dir, phase0 in rotors:
            for b in range(blades_n):
                th0 = phase0 + spin_dir * az_rad + 2.0 * math.pi * b / blades_n
                panels: list[dict[str, Any]] = []
                for idx, rg in enumerate(radial_geom):
                    r_m = rg["r_m"]
                    # 后掠/侧掠方向与旋转方向相反（正值向旋转尾侧后掠）
                    sw = -rg["sw_mag"] * spin_dir
                    sk = -rg["sk_mag"] * spin_dir
                    th = th0 + sk + (sw / max(r_m, 0.02 * radius))
                    x = x_off + rg["rk"] + r_m * math.sin(precone_rad)
                    r_eff = r_m * math.cos(precone_rad)
                    y = r_eff * math.cos(th)
                    z = r_eff * math.sin(th)
                    panels.append({
                        "x": x, "y": y, "z": z,
                        "r_m": r_eff, "r_frac": rg["rf_f"],
                        "chord_m": rg["ch"], "tc": rg["tc"], "cl": rg["load_val"],
                        "panel": idx, "spin_dir": spin_dir, "x_off": x_off,
                    })
                frame_blades.append(panels)
        steps.append({"time_s": period_s * fi / n_frames, "azimuth_deg": az_deg, "blades": frame_blades})
    return steps, sections


def _build_revolved_hub_quads(
    radius: float,
    hub_r: float,
    coaxial: bool,
    coax_dx: float,
    sun_dir: np.ndarray,
    half_vec: np.ndarray,
    n_circ: int = 20,
) -> list[tuple[np.ndarray, tuple[int, int, int], tuple[int, int, int]]]:
    """生成三维抛物线整流鼻锥 + 金属桨毂环 + 共轴传动轴 / 后置电机流线尾锥面片集合。"""
    quads_out: list[tuple[np.ndarray, tuple[int, int, int], tuple[int, int, int]]] = []
    angs = np.linspace(0.0, 2.0 * math.pi, n_circ + 1)
    ca = np.cos(angs)
    sa = np.sin(angs)

    def add_profile(prof: list[tuple[float, float]], base_rgb: tuple[int, int, int],
                    shin: float, spec_s: float) -> None:
        for (x0, r0), (x1, r1) in zip(prof, prof[1:]):
            r0 = max(1e-4 * radius, r0)
            r1 = max(1e-4 * radius, r1)
            dx = x1 - x0
            dr = r1 - r0
            for k in range(n_circ):
                am = 0.5 * (angs[k] + angs[k + 1])
                q = np.array([
                    [x0, r0 * ca[k], r0 * sa[k]],
                    [x0, r0 * ca[k + 1], r0 * sa[k + 1]],
                    [x1, r1 * ca[k + 1], r1 * sa[k + 1]],
                    [x1, r1 * ca[k], r1 * sa[k]],
                ], dtype=float)
                nrm = _norm(np.array([-dr, dx * math.cos(am), dx * math.sin(am)], dtype=float))
                if np.linalg.norm(nrm) < 1e-9:
                    nrm = np.array([0.0, math.cos(am), math.sin(am)], dtype=float)
                fc = _blinn_phong_color(base_rgb, nrm, sun_dir, half_vec, shininess=shin, spec_strength=spec_s)
                quads_out.append((q, fc, fc))

    # 1) 前迎风尖拱整流鼻锥 (-X 方向)
    x_tip = -0.27 * radius
    x_base = -0.048 * radius
    sp_prof = [
        (x_tip + (i / 10.0) * (x_base - x_tip), hub_r * (math.sin(0.5 * math.pi * (i / 10.0)) ** 0.66))
        for i in range(11)
    ]
    add_profile(sp_prof, (206, 216, 230), shin=40.0, spec_s=0.52)

    # 2) 前桨毂夹持环
    add_profile([
        (x_base, hub_r),
        (0.052 * radius, hub_r),
        (0.062 * radius, 0.88 * hub_r),
    ], (64, 78, 98), shin=26.0, spec_s=0.30)

    if coaxial:
        # 共轴不锈钢传动内轴 + 后桨毂环 + 后置整流尾锥（防护紧凑间距避免负 dx 法向翻转或重叠）
        shaft_x0 = 0.052 * radius
        shaft_x1 = coax_dx - 0.052 * radius
        if shaft_x1 > shaft_x0 + 1e-4 * radius:
            add_profile([
                (shaft_x0, 0.42 * hub_r),
                (shaft_x1, 0.42 * hub_r),
            ], (164, 178, 196), shin=44.0, spec_s=0.50)

        rear_front = max(shaft_x0, coax_dx - 0.058 * radius)
        rear_lip = max(rear_front + 1e-4 * radius, coax_dx - 0.048 * radius)
        rear_back = max(rear_lip + 1e-4 * radius, coax_dx + 0.050 * radius)
        rear_end = rear_back + 0.010 * radius
        add_profile([
            (rear_front, 0.88 * hub_r),
            (rear_lip, hub_r),
            (rear_back, hub_r),
            (rear_end, 0.90 * hub_r),
        ], (64, 78, 98), shin=26.0, spec_s=0.30)

        tail_prof = [
            (rear_end + (i / 6.0) * 0.21 * radius,
             0.90 * hub_r * math.cos(0.5 * math.pi * (i / 6.0) * 0.96))
            for i in range(7)
        ]
        add_profile(tail_prof, (94, 108, 128), shin=30.0, spec_s=0.34)
    else:
        # 单桨电机外转子壳体与流线后锥罩
        tail_prof = [
            (0.062 * radius, 0.90 * hub_r),
            (0.155 * radius, 0.88 * hub_r),
            (0.205 * radius, 0.60 * hub_r),
            (0.235 * radius, 0.04 * hub_r),
        ]
        add_profile(tail_prof, (51, 65, 85), shin=28.0, spec_s=0.32)

    return quads_out


def _blade_solid_quads(
    panels: list[dict[str, Any]],
    sections: list[tuple[float, float]],
    beta34: float,
    hub_r: float,
    radius: float,
    vmin: float,
    vmax: float,
    sun_dir: np.ndarray,
    half_vec: np.ndarray,
) -> list[tuple[np.ndarray, tuple[int, int, int], tuple[int, int, int]]]:
    """将单支桨叶径向站位升维构造为闭合三维 NACA 翼型实体曲面（吸力面 + 压力面 + 圆滑叶尖端盖）。"""
    ps_raw = sorted(panels, key=lambda p: p["r_m"])
    if len(ps_raw) < 2:
        return []
    spin_dir = float(ps_raw[0].get("spin_dir", 1.0))
    x_hub = float(ps_raw[0].get("x_off", ps_raw[0]["x"]))

    ps = list(ps_raw)
    # 若来自 VSPAERO .lod 数据（首面板在 ~0.22R 且叶尖平截），自动补齐圆柱桨根柄部与圆滑椭圆叶尖
    if hub_r > 0 and ps[0]["r_m"] > hub_r * 1.04:
        k = (0.96 * hub_r) / max(1e-6, ps[0]["r_m"])
        root = dict(ps[0])
        root["x"] = x_hub
        root["y"] = ps[0]["y"] * k
        root["z"] = ps[0]["z"] * k
        root["r_m"] = 0.96 * hub_r
        root["r_frac"] = ps[0]["r_frac"] * k
        root["chord_m"] = min(ps[0]["chord_m"] * 0.72, 0.70 * hub_r)
        root["tc"] = 0.48
        ps = [root] + ps

    if ps[-1]["chord_m"] > 0.025 * radius:
        tip_in = ps[-1]
        r_last = max(1e-6, tip_in["r_m"])
        r_cap = min(radius * 1.005, r_last + 0.022 * radius)
        scale_t = r_cap / r_last
        cap = dict(tip_in)
        cap["y"] = tip_in["y"] * scale_t
        cap["z"] = tip_in["z"] * scale_t
        cap["r_m"] = r_cap
        cap["r_frac"] = r_cap / max(1e-6, radius)
        cap["chord_m"] = tip_in["chord_m"] * 0.28
        cap["cl"] = tip_in["cl"] * 0.75
        ps.append(cap)

    # 对稀疏 VSPAERO 站位做展向中点加密插值，使 Cl 着色与前后缘曲面过渡更丝滑
    if len(ps) < 22:
        dense_ps: list[dict[str, Any]] = []
        for a, b in zip(ps, ps[1:]):
            dense_ps.append(a)
            mid = dict(a)
            for k_interp in ("x", "y", "z", "r_m", "r_frac", "chord_m", "cl"):
                mid[k_interp] = 0.5 * (float(a.get(k_interp, 0.0)) + float(b.get(k_interp, 0.0)))
            if a.get("tc") is not None and b.get("tc") is not None:
                mid["tc"] = 0.5 * (float(a["tc"]) + float(b["tc"]))
            dense_ps.append(mid)
        dense_ps.append(ps[-1])
        ps = dense_ps

    u_ch = (0.00, 0.16, 0.44, 0.74, 1.00)
    yt_unit = tuple(
        5.0 * (0.2969 * math.sqrt(u) - 0.1260 * u - 0.3516 * u * u + 0.2843 * (u ** 3) - 0.1032 * (u ** 4))
        for u in u_ch
    )
    yc_unit = tuple(4.0 * u * (1.0 - u) for u in u_ch)

    axis = np.array([1.0, 0.0, 0.0], dtype=float)
    n_st = len(ps)
    up_grid = np.zeros((n_st, 5, 3), dtype=float)
    lo_grid = np.zeros((n_st, 5, 3), dtype=float)
    suction_dirs = np.zeros((n_st, 3), dtype=float)
    cls = np.zeros(n_st, dtype=float)

    for ir, p in enumerate(ps):
        c = np.array([p["x"], p["y"], p["z"]], dtype=float)
        rf = max(0.12, min(1.02, float(p["r_frac"])))
        t01 = max(0.0, min(1.0, (rf - 0.20) / 0.80))
        rad = _norm(np.array([0.0, c[1], c[2]], dtype=float))
        if np.linalg.norm(rad) < 1e-9:
            rad = np.array([0.0, 1.0, 0.0], dtype=float)
        # 旋转前进切向
        e_tan = _norm(np.cross(axis, rad)) * spin_dir
        tw = math.radians(max(4.0, min(68.0, _interp_twist(sections, rf, beta34))))
        # LE -> TE 弦向单位向量（前缘朝旋转迎风侧 +e_tan，后缘向下游 +X 倾斜 tw）
        e_chord = _norm(-e_tan * math.cos(tw) + axis * math.sin(tw))
        e_suction = _norm(np.cross(e_chord, rad))
        if e_suction[0] > 0.0:
            e_suction = -e_suction
        suction_dirs[ir] = e_suction

        ch = max(1e-4, float(p["chord_m"]))
        tc = float(p.get("tc") or (0.24 * (1.0 - 0.66 * t01)))
        camber = 0.026 * (1.0 - 0.45 * t01) * min(1.0, max(0.0, (rf - 0.14) / 0.08))
        cls[ir] = float(p.get("cl") or 0.0)

        for ic in range(5):
            uc = u_ch[ic]
            chord_pt = c + e_chord * ((uc - 0.38) * ch)
            h_up = ch * (camber * yc_unit[ic] + tc * yt_unit[ic])
            h_lo = ch * (camber * yc_unit[ic] - tc * yt_unit[ic])
            up_grid[ir, ic] = chord_pt + e_suction * h_up
            lo_grid[ir, ic] = chord_pt + e_suction * h_lo

    out_quads: list[tuple[np.ndarray, tuple[int, int, int], tuple[int, int, int]]] = []
    for ir in range(n_st - 1):
        cl_mid = 0.5 * float(cls[ir] + cls[ir + 1])
        base_col = _cl_color(cl_mid, vmin, vmax)
        # 压力面（背风面）略沉稳，突出三维正反面体积对比
        lo_base = (int(base_col[0] * 0.78), int(base_col[1] * 0.80), int(base_col[2] * 0.84))
        h_up = _norm(suction_dirs[ir] + suction_dirs[ir + 1])
        h_lo = -h_up

        for ic in range(4):
            q_up = np.stack([up_grid[ir, ic], up_grid[ir + 1, ic], up_grid[ir + 1, ic + 1], up_grid[ir, ic + 1]], axis=0)
            n_up = _norm(np.cross(q_up[1] - q_up[0], q_up[3] - q_up[0]))
            if float(np.dot(n_up, h_up)) < 0.0:
                n_up = -n_up
            shin_u = 36.0 if ic == 0 else 24.0
            spec_u = 0.42 if ic == 0 else 0.26
            fc_up = _blinn_phong_color(base_col, n_up, sun_dir, half_vec, shininess=shin_u, spec_strength=spec_u)
            out_quads.append((q_up, fc_up, fc_up))

            q_lo = np.stack([lo_grid[ir, ic], lo_grid[ir, ic + 1], lo_grid[ir + 1, ic + 1], lo_grid[ir + 1, ic]], axis=0)
            n_lo = _norm(np.cross(q_lo[1] - q_lo[0], q_lo[3] - q_lo[0]))
            if float(np.dot(n_lo, h_lo)) < 0.0:
                n_lo = -n_lo
            fc_lo = _blinn_phong_color(lo_base, n_lo, sun_dir, half_vec, shininess=16.0, spec_strength=0.14)
            out_quads.append((q_lo, fc_lo, fc_lo))

    # 闭合叶尖端盖
    tip_col = _cl_color(float(cls[-1]), vmin, vmax)
    tip_dir = _norm(up_grid[-1, 2] - up_grid[-2, 2])
    for ic in range(4):
        q_tip = np.stack([up_grid[-1, ic], up_grid[-1, ic + 1], lo_grid[-1, ic + 1], lo_grid[-1, ic]], axis=0)
        fc_t = _blinn_phong_color(tip_col, tip_dir, sun_dir, half_vec, shininess=20.0, spec_strength=0.20)
        out_quads.append((q_tip, fc_t, fc_t))

    return out_quads


def _build_studio_background_2x(w2: int, h2: int) -> Image.Image:
    """生成风洞流场可视化工作室柔和浅灰蓝渐变底图（兼顾内嵌播放器与 Word 报告白纸印刷对比度）。"""
    y = np.linspace(0.0, 1.0, h2, dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, w2, dtype=np.float32)[None, :]
    # 柔和径向亮斑突出中心转子
    rad2 = ((x - 0.44) / 0.55) ** 2 + ((y - 0.50) / 0.55) ** 2
    glow = np.exp(-1.4 * rad2)

    r = np.clip(241.0 + (226.0 - 241.0) * y + 12.0 * glow, 0, 255).astype(np.uint8)
    g = np.clip(246.0 + (234.0 - 246.0) * y + 10.0 * glow, 0, 255).astype(np.uint8)
    b = np.clip(252.0 + (244.0 - 252.0) * y + 6.0 * glow, 0, 255).astype(np.uint8)
    a = np.full((h2, w2), 255, dtype=np.uint8)
    return Image.fromarray(np.stack([r, g, b, a], axis=2), mode="RGBA")


def _compose_gif_from_images(rgb_frames: list[Image.Image], gif_path: Path, fps: int) -> Path | None:
    try:
        imgs = [im.convert("P", palette=Image.ADAPTIVE, colors=192) for im in rgb_frames]
        if not imgs:
            return None
        dur_ms = max(25, int(round(1000.0 / max(1, fps))))
        imgs[0].save(
            gif_path, save_all=True, append_images=imgs[1:],
            duration=dur_ms, loop=0, optimize=True, disposal=2,
        )
        return gif_path if gif_path.is_file() else None
    except Exception:
        return None


def _compose_gif(frame_paths: list[Path], gif_path: Path, fps: int) -> Path | None:
    try:
        rgb_frames: list[Image.Image] = []
        for p in frame_paths:
            with Image.open(p) as raw_im:
                rgb_frames.append(raw_im.convert("RGB"))
        return _compose_gif_from_images(rgb_frames, gif_path, fps)
    except Exception:
        return None


def _compose_mp4(frames_dir: Path, mp4_path: Path, fps: int) -> Path | None:
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        return None
    cmd = [
        ffmpeg, "-y", "-framerate", str(max(1, int(fps))),
        "-start_number", "0", "-i", str(frames_dir / "frame_%03d.png"),
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(mp4_path),
    ]
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                              errors="replace", creationflags=flags)
        if proc.returncode == 0 and mp4_path.is_file() and mp4_path.stat().st_size > 0:
            return mp4_path
    except Exception:
        pass
    return None


def render_propeller_animation(
    spec: dict[str, Any],
    out_dir: str | Path,
    *,
    work_dir: str | Path | None = None,
    performance: dict[str, Any] | None = None,
    bemt_eval: dict[str, Any] | None = None,
    fps: int = 12,
    n_frames: int = 36,
    width: int = 840,
    height: int = 580,
    logger: Any = None,
) -> dict[str, Any]:
    """渲染螺旋桨 3D 旋转与 BEMT 螺旋尾迹高保真动画（输出 MP4 + GIF + 帧序列 + 封面 PNG + 预览帧包）。"""
    t0 = time.perf_counter()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    frames_dir = out / "anim_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    for old in frames_dir.glob("frame_*.png"):
        old.unlink(missing_ok=True)

    diam = max(0.05, float(spec.get("diameter_m") or 0.508))
    radius = 0.5 * diam
    blades_n = max(2, int(spec.get("blade_count") or 4))
    pitch = max(0.02, float(spec.get("pitch_m") or 0.3048))
    rpm = max(100.0, float(spec.get("rpm") or 3500.0))
    alt_m = float(spec["altitude_m"]) if spec.get("altitude_m") is not None else 500.0
    vinf_raw = (spec.get("advanced") or {}).get("vinf_ms")
    if vinf_raw is None:
        vinf_raw = spec.get("vinf_ms")
    vinf = float(vinf_raw) if vinf_raw is not None else 0.0
    coaxial = str(spec.get("rotor_config") or "single").lower() == "coaxial"
    coax_dx = max(0.02, float(spec.get("coaxial_spacing_m") or 0.15))
    beta34 = math.degrees(math.atan(pitch / max(2.0 * math.pi * 0.75 * radius, 1e-6)))

    perf = dict(performance or {})
    bemt = dict(bemt_eval or {})
    if not bemt:
        try:
            bemt = bemt_presizer.evaluate_bemt(
                diameter_m=diam, blade_count=blades_n, pitch_m=pitch, rpm=rpm,
                altitude_m=alt_m,
                vinf_ms=vinf, prop_type=str(spec.get("prop_type") or "electric"),
                rotor_config=str(spec.get("rotor_config") or "single"),
                coaxial_spacing_m=coax_dx,
                shape=spec.get("shape") if isinstance(spec.get("shape"), dict) else None,
            )
        except Exception:
            bemt = {}

    thrust_n = (
        float(perf["thrust_n"]) if perf.get("thrust_n") is not None
        else (float(bemt["thrust_n"]) if bemt.get("thrust_n") is not None else 12.0)
    )
    power_w = (
        float(perf["power_w"]) if perf.get("power_w") is not None
        else (float(bemt["power_w"]) if bemt.get("power_w") is not None else 180.0)
    )
    from . import air as _air
    rho_isa = float(_air.atmosphere(alt_m)["rho"])
    rho = float(bemt.get("rho_kgm3") or rho_isa)
    area = math.pi * radius * radius
    v_i = math.sqrt(max(0.1, abs(thrust_n)) / max(1e-6, 2.0 * rho * area))
    v_axial_vis = max(2.0, (vinf + v_i) * WAKE_VIS_AXIAL_SCALE)

    source = "parametric_bemt"
    load_label = "载荷"
    steps: list[dict[str, Any]] = []
    sections: list[tuple[float, float]] = []
    rotor_groups: list[dict[str, Any]] = []
    target_frames = max(16, min(60, int(n_frames)))
    if work_dir is not None:
        lod_steps, lod_sec, lod_label, rotor_groups = _parse_lod_steps(Path(work_dir), diam)
        if len(lod_steps) >= 8:
            # 多圈计算时优先取最后一圈以呈现周期稳态，并按 n_frames 等距抽帧
            period_s = 60.0 / rpm
            t_end = float(lod_steps[-1].get("time_s", 0.0))
            t_span = t_end - float(lod_steps[0].get("time_s", 0.0))
            if t_span > 1.25 * period_s:
                last_rev = [s for s in lod_steps if float(s.get("time_s", 0.0)) >= t_end - period_s * 1.02]
                if len(last_rev) >= 8:
                    lod_steps = last_rev
            if len(lod_steps) > target_frames:
                idxs = np.linspace(0, len(lod_steps) - 1, target_frames).round().astype(int)
                uniq_idxs = list(dict.fromkeys(int(i) for i in idxs))
                steps = [lod_steps[i] for i in uniq_idxs]
            else:
                steps = lod_steps
            sections = lod_sec
            load_label = lod_label
            if len(rotor_groups) >= 2:
                coaxial = True
                coax_dx = max(0.02, abs(rotor_groups[-1]["x_off"] - rotor_groups[0]["x_off"]))
            source = "vspaero_lod"

    if not steps:
        steps, sections = _build_parametric_steps(spec, bemt, n_frames=target_frames)
        source = "parametric_bemt"
        load_label = "载荷"

    all_cl = [float(p.get("cl") or 0.0) for st in steps for b in st["blades"] for p in b]
    if all_cl:
        arr_cl = np.asarray(all_cl, dtype=float)
        vmin = float(np.percentile(arr_cl, 5))
        vmax = float(np.percentile(arr_cl, 95))
        if vmax - vmin < 1e-4:
            vmin, vmax = max(0.0, vmin - 0.1), vmax + 0.1
    else:
        vmin, vmax = 0.0, 1.0

    # 2x 超采样画布尺寸
    ss = 2
    w2, h2 = width * ss, height * ss
    basis = _camera_basis(yaw_deg=136.0, elev_deg=23.0)
    right, up, fwd, view_dir = basis
    sun_dir = _norm(np.array([-0.55, 0.36, 0.75], dtype=float))
    half_vec = _norm(sun_dir + view_dir)

    # 固定相机视窗包围盒，保证 360° 旋转零抖动（含推力箭头尖端 [-0.68R, 0, 0]）
    world_pts: list[np.ndarray] = [
        np.array([[-0.68 * radius, 0.0, 0.0], [(coax_dx if coaxial else 0.0) + 0.30 * radius, 0.0, 0.0]], dtype=float)
    ]
    sample_idx = [0, len(steps) // 3, (2 * len(steps)) // 3, len(steps) - 1]
    for si in sorted(set(sample_idx)):
        for b in steps[si]["blades"]:
            pts_b = np.array([[p["x"], p["y"], p["z"]] for p in b], dtype=float)
            world_pts.append(pts_b)
            tip = max(b, key=lambda p: p["r_m"])
            wpts = _wake_helix(
                np.array([tip["x"], tip["y"], tip["z"]]), tip["r_m"], rpm, v_axial_vis,
                spin_sign=float(tip.get("spin_dir", 1.0)),
            )
            world_pts.append(wpts)

    cat = np.concatenate(world_pts, axis=0)
    ref_len = max(radius, 0.05)
    p_tmp, _ = _project(cat, basis, 1.0, (0.0, 0.0), ref_len)
    sx, sy = p_tmp[:, 0], p_tmp[:, 1]
    pad_l, pad_r, pad_t, pad_b = 52.0 * ss, 108.0 * ss, 62.0 * ss, 46.0 * ss
    span_x = max(1e-4, float(sx.max() - sx.min()))
    span_y = max(1e-4, float(sy.max() - sy.min()))
    scale = min((w2 - pad_l - pad_r) / span_x, (h2 - pad_t - pad_b) / span_y) * 0.96
    cx = pad_l + (w2 - pad_l - pad_r) * 0.5 - 0.5 * float(sx.min() + sx.max()) * scale
    cy = pad_t + (h2 - pad_t - pad_b) * 0.5 - 0.5 * float(sy.min() + sy.max()) * scale
    center = (cx, cy)

    hub_r = 0.145 * radius
    static_hub_quads = _build_revolved_hub_quads(radius, hub_r, coaxial, coax_dx, sun_dir, half_vec, n_circ=32)
    # 静态桨毂/鼻锥/尾锥与相机相对位置恒定，预投影一次加速全部帧渲染
    projected_hub_prims: list[tuple[float, int, Any, tuple[int, int, int, int], Any]] = []
    for q3, fc, ec in static_hub_quads:
        p2, dp = _project(q3, basis, scale, center, ref_len)
        projected_hub_prims.append((float(dp.mean()), 0, [tuple(p) for p in p2], fc + (255,), ec + (255,)))
    base_bg_2x = _build_studio_background_2x(w2, h2)

    # 预绘静态参考环、色标栏与顶部标题横幅到背景模板，加速逐帧合成
    ring_ang = np.linspace(0.0, 2.0 * math.pi, 65)
    ring_cs, ring_sn = np.cos(ring_ang), np.sin(ring_ang)
    omega = 2.0 * math.pi * max(rpm, 60.0) / 60.0
    wake_total_x = v_axial_vis * WAKE_REVS * (2.0 * math.pi / omega)

    font_title = _get_font(15)
    font_sub = _get_font(12)
    font_small = _get_font(11)

    src_cn = f"VSPAERO 非定常载荷({load_label}) + BEMT 螺旋尾迹" if source == "vspaero_lod" else "3D 参数化桨叶 + BEMT 载荷/尾迹"
    cfg_cn = "共轴双桨" if coaxial else "单桨"
    frame_paths: list[Path] = []
    rgb_frames: list[Image.Image] = []
    resample_filter = getattr(getattr(Image, "Resampling", Image), "BILINEAR")

    for fi, st in enumerate(steps):
        canvas_2x = base_bg_2x.copy()
        draw_2x = ImageDraw.Draw(canvas_2x, "RGBA")

        # 1) 底层：旋转盘面透视基准圆环 + BEMT 滑流收缩边界虚线环 + 旋转轴与推力矢量
        rotor_xs = [0.0, coax_dx] if coaxial else [0.0]
        for idx_rx, rx_pos in enumerate(rotor_xs):
            for r_fac, alpha_r in ((1.00, 120), (0.75, 65)):
                r_pts = np.stack([np.full_like(ring_ang, rx_pos), (radius * r_fac) * ring_cs, (radius * r_fac) * ring_sn], axis=1)
                p2_r, _ = _project(r_pts, basis, scale, center, ref_len)
                rc = (37, 99, 235, alpha_r) if idx_rx == 0 else (217, 119, 6, alpha_r)
                draw_2x.line([tuple(p) for p in p2_r], fill=rc, width=2 if r_fac > 0.9 else 1)

        # 下游滑流收缩截面参考环
        for u_ring in (0.45, 0.92):
            r_sh = radius * ((1.0 - WAKE_SHRINK) + WAKE_SHRINK * math.exp(-3.4 * u_ring))
            x_sh = (coax_dx if coaxial else 0.0) + u_ring * wake_total_x
            r_pts = np.stack([np.full_like(ring_ang, x_sh), r_sh * ring_cs, r_sh * ring_sn], axis=1)
            p2_r, _ = _project(r_pts, basis, scale, center, ref_len)
            draw_2x.line([tuple(p) for p in p2_r], fill=(148, 163, 184, 70), width=1)

        # 下游尾流中心轴线（位于转子后方底层）
        ax_pts, _ = _project(
            np.array([
                [-0.68 * radius, 0.0, 0.0],
                [-0.30 * radius, 0.0, 0.0],
                [(coax_dx if coaxial else 0.0) + 0.22 * radius, 0.0, 0.0],
                [(coax_dx if coaxial else 0.0) + wake_total_x * 1.02, 0.0, 0.0],
            ], dtype=float),
            basis, scale, center, ref_len,
        )
        draw_2x.line([tuple(ax_pts[2]), tuple(ax_pts[3])], fill=(148, 163, 184, 155), width=2)

        # 2) 统一三维深度图元池：闭合三维桨毂/鼻锥 + 闭合三维 Cl 载荷翼型桨叶 + 双层发光螺旋叶尖涡带与毂涡
        # item: (depth, kind, coords, fill_rgba, edge_rgba_or_width)
        prims: list[tuple[float, int, Any, tuple[int, int, int, int], Any]] = []

        # 2a) 三维流线桨毂/鼻锥/尾锥（复用预投影缓存）
        prims.extend(projected_hub_prims)

        # 2b) 三维翼型扭转桨叶（按真实 Cl 连续着色 + 三维曲面高光）
        for panels in st["blades"]:
            for q3, fc, ec in _blade_solid_quads(panels, sections, beta34, hub_r, radius, vmin, vmax, sun_dir, half_vec):
                p2, dp = _project(q3, basis, scale, center, ref_len)
                prims.append((float(dp.mean()), 0, [tuple(p) for p in p2], fc + (255,), ec + (255,)))

        # 2c) 叶尖涡螺旋涡管（外层半透明光晕 + 内层高亮涡核）与中心诱导毂涡，参与真实三维前后遮挡排序
        for panels in st["blades"]:
            if not panels:
                continue
            tip = max(panels, key=lambda p: p["r_m"])
            sdir = float(tip.get("spin_dir", 1.0))
            wpts = _wake_helix(
                np.array([tip["x"], tip["y"], tip["z"]]), tip["r_m"], rpm, v_axial_vis, spin_sign=sdir,
            )
            p2, dp = _project(wpts, basis, scale, center, ref_len)
            nseg = len(p2) - 1
            for k in range(nseg):
                u = k / max(1, nseg)
                fade = (1.0 - u) ** 1.22
                a_glow = max(6, min(95, int(round(78 * fade))))
                a_core = max(14, min(235, int(round(218 * fade))))
                if sdir >= 0:
                    c_glow = (14, 165, 233, a_glow)
                    c_core = (2, 118, 214, a_core)
                else:
                    c_glow = (249, 115, 22, a_glow)
                    c_core = (217, 78, 12, a_core)
                d_seg = 0.5 * float(dp[k] + dp[k + 1])
                seg = [tuple(p2[k]), tuple(p2[k + 1])]
                w_glow = max(2, int(round(7.0 - 4.0 * u)))
                w_core = max(1, int(round(3.2 - 1.6 * u)))
                prims.append((d_seg + 1e-4 * radius, 1, seg, c_glow, w_glow))
                prims.append((d_seg, 1, seg, c_core, w_core))

        # 中心毂涡螺旋流线（共轴构型绘制前后双旋向弱毂涡）
        az_now = math.radians(float(st.get("azimuth_deg", 0.0)))
        x_hv0 = (coax_dx if coaxial else 0.0) + 0.22 * radius
        hv_n = 36
        hv_u = np.linspace(0.0, 1.0, hv_n + 1)
        hv_specs = [(1.0, (71, 125, 196))]
        if coaxial:
            hv_specs.append((-1.0, (217, 119, 6)))
        for hv_sign, hv_rgb in hv_specs:
            hv_ang = hv_sign * az_now - hv_sign * hv_u * 2.0 * math.pi * 2.2 + (0.0 if hv_sign > 0 else math.pi)
            hv_r = (0.055 * radius) * (1.0 - 0.35 * hv_u)
            hv_pts = np.stack([x_hv0 + hv_u * (wake_total_x * 0.88), hv_r * np.cos(hv_ang), hv_r * np.sin(hv_ang)], axis=1)
            hv_p2, hv_dp = _project(hv_pts, basis, scale, center, ref_len)
            for k in range(hv_n):
                u = k / hv_n
                ah = max(8, int(round((125 if coaxial else 135) * (1.0 - u))))
                prims.append((
                    0.5 * float(hv_dp[k] + hv_dp[k + 1]),
                    1,
                    [tuple(hv_p2[k]), tuple(hv_p2[k + 1])],
                    hv_rgb + (ah,),
                    2,
                ))

        # 由远及近统一画家排序（depth 越大离相机越远，先画远处再画近处）
        prims.sort(key=lambda item: -item[0])
        for _d, kind, coords, fill_c, extra in prims:
            if kind == 0:
                draw_2x.polygon(coords, fill=fill_c, outline=extra)
            else:
                draw_2x.line(coords, fill=fill_c, width=extra)

        # 迎风侧 (-X) 推力矢量箭头（起点位于整流鼻锥尖端前方，负推力时反向指向 +X）
        if thrust_n >= 0.0:
            p_tail, p_head = ax_pts[1], ax_pts[0]
            th_col = (5, 150, 105, 235)
            th_head_col = (5, 150, 105, 245)
        else:
            p_tail, p_head = ax_pts[0], ax_pts[1]
            th_col = (220, 38, 38, 235)
            th_head_col = (220, 38, 38, 245)
        draw_2x.line([tuple(p_tail), tuple(p_head)], fill=th_col, width=5)
        dx_t = float(p_head[0] - p_tail[0])
        dy_t = float(p_head[1] - p_tail[1])
        lt = math.hypot(dx_t, dy_t)
        ux_t, uy_t = (dx_t / lt, dy_t / lt) if lt > 4.0 else (1.0, 0.0)
        if lt > 6.0 and abs(thrust_n) > 1e-6:
            ah = [
                (float(p_head[0]), float(p_head[1])),
                (float(p_head[0] - 16.0 * ux_t + 7.5 * uy_t), float(p_head[1] - 16.0 * uy_t - 7.5 * ux_t)),
                (float(p_head[0] - 16.0 * ux_t - 7.5 * uy_t), float(p_head[1] - 16.0 * uy_t + 7.5 * ux_t)),
            ]
            draw_2x.polygon(ah, fill=th_head_col)

        # 2x 超采样抗锯齿下采样至目标分辨率
        img = canvas_2x.resize((width, height), resample_filter)
        draw = ImageDraw.Draw(img, "RGBA")

        # 3) 顶部半透明信息栏 + 右侧精细化 Cl 载荷色标卡
        draw.rectangle([0, 0, width, 54], fill=(248, 250, 252, 222))
        draw.line([(0, 54), (width, 54)], fill=(203, 213, 225, 255), width=1)

        cb_card_x0, cb_card_y0 = width - 74, 70
        cb_card_x1, cb_card_y1 = width - 10, height - 66
        draw.rounded_rectangle([cb_card_x0, cb_card_y0, cb_card_x1, cb_card_y1],
                               radius=6, fill=(255, 255, 255, 218), outline=(203, 213, 225, 240))
        cb_x = cb_card_x0 + 10
        cb_y0, cb_h, cb_w = cb_card_y0 + 24, (cb_card_y1 - cb_card_y0) - 36, 13
        for py in range(cb_h):
            t_v = 1.0 - py / max(1, cb_h - 1)
            c_rgb = _cl_color(vmin + t_v * (vmax - vmin), vmin, vmax)
            draw.line([(cb_x, cb_y0 + py), (cb_x + cb_w, cb_y0 + py)], fill=c_rgb + (255,))
        draw.rectangle([cb_x, cb_y0, cb_x + cb_w, cb_y0 + cb_h], outline=(100, 116, 139, 255))
        draw.text((cb_x - 1, cb_card_y0 + 5), load_label, fill=(15, 23, 42, 255), font=font_small)
        for frac_tick in (0.0, 0.25, 0.50, 0.75, 1.0):
            yy = int(round(cb_y0 + (1.0 - frac_tick) * (cb_h - 1)))
            val_t = vmin + frac_tick * (vmax - vmin)
            draw.line([(cb_x + cb_w, yy), (cb_x + cb_w + 3, yy)], fill=(100, 116, 139, 255), width=1)
            draw.text((cb_x + cb_w + 5, yy - 6), f"{val_t:.2f}", fill=(51, 65, 85, 255), font=font_small)

        # 推力矢量标签（沿推力箭头前向偏移，避免压在整流锥或桨叶上）
        p_th_lbl = (float(p_head[0]) / ss, float(p_head[1]) / ss)
        lbl_x = min(width - 135.0, max(12.0, p_th_lbl[0] + (8.0 if ux_t >= 0 else -46.0)))
        lbl_y = min(height - 52.0, max(58.0, p_th_lbl[1] + 5.0 * uy_t - 7.0))
        lbl_txt = "推力 T" if thrust_n >= 0.0 else "推力 T(负)"
        lbl_col = (4, 120, 87, 255) if thrust_n >= 0.0 else (185, 28, 28, 255)
        draw.text((lbl_x, lbl_y), lbl_txt, fill=lbl_col, font=font_small)

        # 4) 顶部与底部工程标注
        title_txt = (
            f"螺旋桨 3D 旋转与尾迹动画 · D={diam*1000:.0f}mm  {blades_n}叶 {cfg_cn}  "
            f"{rpm:.0f} rpm  T={thrust_n:.1f} N  P={power_w:.0f} W"
        )
        draw.text((16, 8), title_txt, fill=(15, 23, 42, 255), font=font_title)
        draw.text((16, 31), f"数据源：{src_cn}  |  诱导速度 vi={v_i:.2f} m/s  |  3/4R桨距角 {beta34:.1f}°",
                  fill=(71, 85, 105, 255), font=font_sub)

        draw.rectangle([0, height - 30, width, height], fill=(248, 250, 252, 210))
        draw.line([(0, height - 30), (width, height - 30)], fill=(203, 213, 225, 220), width=1)
        az_s = f"帧 {fi + 1:02d}/{len(steps):02d}  方位角 {float(st.get('azimuth_deg', 0.0)):5.1f}°"
        draw.text((16, height - 23), f"OpenVSP AI {PRODUCT_VERSION} · 三维厚度桨叶载荷着色与 BEMT 收缩螺旋尾迹", fill=(100, 116, 139, 255), font=font_small)
        draw.text((width - 195, height - 23), az_s, fill=(51, 65, 85, 255), font=font_small)

        fp = frames_dir / f"frame_{fi:03d}.png"
        rgb_img = img.convert("RGB")
        rgb_img.save(fp)
        frame_paths.append(fp)
        rgb_frames.append(rgb_img)

    cover_path = out / "prop_cover.png"
    if frame_paths:
        shutil.copy2(frame_paths[len(frame_paths) // 2], cover_path)

    # 直接复用内存中的 RGB 帧写出二进制预览包与 GIF，避免重复从磁盘解码 PNG
    preview_bin_path = out / "prop_anim_preview.bin"
    pw, ph = 640, 442
    try:
        with preview_bin_path.open("wb") as bf:
            bf.write(struct.pack("<III", len(rgb_frames), pw, ph))
            for rgb_img in rgb_frames:
                bf.write(rgb_img.resize((pw, ph), resample_filter).tobytes())
    except Exception:
        try:
            preview_bin_path.unlink(missing_ok=True)
        except OSError:
            pass
        preview_bin_path = None

    gif_path = _compose_gif_from_images(rgb_frames, out / "prop_animation.gif", fps=fps)
    mp4_path = _compose_mp4(frames_dir, out / "prop_animation.mp4", fps=fps)
    elapsed = round(time.perf_counter() - t0, 2)
    if logger is not None:
        mp4_note = mp4_path.name if mp4_path else "无（未检测到可用 ffmpeg）"
        logger.status(
            f"[prop-anim] 3D 旋转尾迹动画生成完成（{source}，{len(frame_paths)} 帧，耗时 {elapsed:.2f}s）："
            f"GIF={gif_path.name if gif_path else '无'}，MP4={mp4_note}"
        )
    return {
        "ok": bool(frame_paths and (gif_path or mp4_path or (preview_bin_path and preview_bin_path.is_file()))),
        "source": source,
        "load_label": load_label,
        "frames_count": len(frame_paths),
        "frames_dir": str(frames_dir),
        "preview_bin_path": str(preview_bin_path) if (preview_bin_path and preview_bin_path.is_file()) else None,
        "cover_path": str(cover_path) if cover_path.is_file() else None,
        "gif_path": str(gif_path) if gif_path else None,
        "mp4_path": str(mp4_path) if mp4_path else None,
        "has_mp4": mp4_path is not None,
        "elapsed_s": elapsed,
    }
