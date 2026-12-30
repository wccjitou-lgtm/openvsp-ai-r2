# -*- coding: utf-8 -*-
"""螺旋桨模块路径与 OpenVSP 运行时适配层（对接 OpenVSP-R2 内置 OpenVSP/VSPAERO）。"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

def ascii_temp_root(subdir: str = "OpenVSP_R2_prop") -> Path:
    """返回确保纯 ASCII 且可写的运行时根目录（规避中文 Windows 用户名导致 OpenVSP/VSPAERO 静默失败）。"""
    env_override = os.environ.get("OPENVSP_PROP_RUNS_DIR")
    if env_override and str(env_override).isascii():
        try:
            d = Path(env_override)
            d.mkdir(parents=True, exist_ok=True)
            return d
        except OSError:
            pass
    from ..vsp_bridge import ascii_temp_root as _core_ascii_temp_root
    return _core_ascii_temp_root(subdir)


AI_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = AI_ROOT / "assets"
RUNTIME_BASE = ascii_temp_root("OpenVSP_R2_prop_runtime")
CUSTOM_AIRFOILS_DIR = RUNTIME_BASE / "custom_airfoils"
RUNS_DIR = ascii_temp_root("OpenVSP_R2_prop_runs")


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def setup_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def resolve_openvsp_root() -> Path | None:
    from ..vsp_bridge import find_openvsp_root
    root = find_openvsp_root()
    return Path(root) if root else None


def init_openvsp():
    from ..vsp_bridge import ensure_openvsp
    return ensure_openvsp()


def _find_exe(root: Path, name: str) -> Path | None:
    exe = f"{name}.exe" if os.name == "nt" else name
    for cand in (
        root / exe,
        root / "python" / "openvsp" / "openvsp" / exe,
    ):
        if cand.is_file():
            return cand
    return None


def vsp_paths() -> dict[str, str]:
    root = resolve_openvsp_root()
    if root is None:
        return {}
    vspaero = _find_exe(root, "vspaero")
    if vspaero is None:
        try:
            vsp = init_openvsp()
            vp = Path(vsp.GetVSPAEROPath()) / ("vspaero.exe" if os.name == "nt" else "vspaero")
            if vp.is_file():
                vspaero = vp
        except Exception:
            pass
    vspviewer = _find_exe(root, "vspviewer")
    vsp_exe = _find_exe(root, "vsp")
    return {
        "root": str(root),
        "vspaero": str(vspaero or ""),
        "vspviewer": str(vspviewer or ""),
        "vsp": str(vsp_exe or ""),
        "python_api": str(root / "python"),
        "ffmpeg": "",
        "airfoil_dir": str(root / "airfoil"),
    }


def subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    root = resolve_openvsp_root()
    if root:
        env["PATH"] = str(root) + os.pathsep + env.get("PATH", "")
    return env


__all__ = [
    "AI_ROOT",
    "ASSETS_DIR",
    "RUNTIME_BASE",
    "CUSTOM_AIRFOILS_DIR",
    "RUNS_DIR",
    "ascii_temp_root",
    "utc_now_iso",
    "setup_stdout",
    "resolve_openvsp_root",
    "init_openvsp",
    "vsp_paths",
    "subprocess_env",
]
