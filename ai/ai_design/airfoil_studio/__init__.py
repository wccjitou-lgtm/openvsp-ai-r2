# -*- coding: utf-8 -*-
"""OpenVSP-R2 翼型 AI 设计工作室（UIUC 1,647 翼型库 + XFOIL 6.99 + PARSEC-10 GA + OpenVSP 联动）。"""
from __future__ import annotations

from .airfoil_core import Airfoil, list_library, load_library_airfoil, modify_airfoil, naca4, parse_dat_text
from .airfoil_designer import build_airfoil_vsp3, parse_airfoil_request, run_airfoil_design
from .airfoil_optimizer import ParsecParams, fit_parsec, optimize_airfoil, parsec_geometry
from .airfoil_xfoil import analyze_airfoil, status as xfoil_status

__all__ = [
    "Airfoil",
    "ParsecParams",
    "list_library",
    "load_library_airfoil",
    "modify_airfoil",
    "naca4",
    "parse_dat_text",
    "analyze_airfoil",
    "xfoil_status",
    "fit_parsec",
    "parsec_geometry",
    "optimize_airfoil",
    "parse_airfoil_request",
    "build_airfoil_vsp3",
    "run_airfoil_design",
]
