# -*- coding: utf-8 -*-
"""OpenVSP-R2 螺旋桨 AI 设计工作室（OpenVSP 原生 PROP + VSPAERO 非定常 + BEMT 反推 + GA 优化）。"""
from __future__ import annotations

from .bemt_presizer import evaluate_bemt, presize_propeller
from .genetic_optimizer import optimize_design
from .inverse_design import inverse_design
from .nl_parser import parse_propeller_nl
from .openvsp_core import build_propeller, full_forward
from .prop_designer import run_propeller_design
from .prop_profiles import PROP_TYPES, get_profile, normalize_prop_type

__all__ = [
    "PROP_TYPES",
    "get_profile",
    "normalize_prop_type",
    "evaluate_bemt",
    "presize_propeller",
    "parse_propeller_nl",
    "build_propeller",
    "full_forward",
    "inverse_design",
    "optimize_design",
    "run_propeller_design",
]
