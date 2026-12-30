# -*- coding: utf-8 -*-
"""纯标准库螺旋桨数据模型（替代 Pydantic，兼容 model_dump() 接口）。"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any


def _clamp(v: float, lo: float, hi: float, default: float | None = None) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = float("nan")
    if not math.isfinite(x):
        return lo if default is None else max(lo, min(hi, float(default)))
    return max(lo, min(hi, x))


@dataclass
class AdvancedOptions:
    af: float = 115.0
    cli: float = 0.54
    vinf_ms: float = 0.0
    revs: int = 2
    steps_per_rev: int = 20
    wake_iters: int = 1
    wake_nodes: int = 16
    n_cpu: int = 4
    tess_u: int = 17
    tess_w: int = 25
    render_movie: bool = False
    make_gif: bool = False
    movie_fps: int = 6

    def __post_init__(self) -> None:
        self.af = _clamp(self.af, 20.0, 300.0, 115.0)
        self.cli = _clamp(self.cli, 0.05, 1.2, 0.54)
        self.vinf_ms = _clamp(self.vinf_ms, 0.0, 120.0, 0.0)
        self.revs = int(_clamp(self.revs, 1, 10, 2))
        self.steps_per_rev = int(_clamp(self.steps_per_rev, 10, 72, 20))
        self.wake_iters = int(_clamp(self.wake_iters, 1, 10, 1))
        self.wake_nodes = int(_clamp(self.wake_nodes, 8, 128, 16))
        self.n_cpu = int(_clamp(self.n_cpu, 1, 64, 4))
        self.tess_u = int(_clamp(self.tess_u, 9, 61, 17))
        self.tess_w = int(_clamp(self.tess_w, 9, 61, 25))

    def model_dump(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ShapeOptions:
    chord_root: float = 1.0
    chord_mid: float = 1.0
    chord_tip: float = 1.0
    twist_root: float = 0.0
    twist_tip: float = 0.0
    thickness_root: float = 1.0
    thickness_tip: float = 1.0
    rake_root: float = 0.0
    rake_tip: float = 0.0
    sweep_root: float = 0.0
    sweep_tip: float = 0.0
    skew_root: float = 0.0
    skew_tip: float = 0.0
    precone_deg: float = 0.0

    def __post_init__(self) -> None:
        self.chord_root = _clamp(self.chord_root, 0.4, 1.8, 1.0)
        self.chord_mid = _clamp(self.chord_mid, 0.4, 1.8, 1.0)
        self.chord_tip = _clamp(self.chord_tip, 0.4, 1.8, 1.0)
        self.twist_root = _clamp(self.twist_root, -15.0, 15.0, 0.0)
        self.twist_tip = _clamp(self.twist_tip, -15.0, 15.0, 0.0)
        self.thickness_root = _clamp(self.thickness_root, 0.5, 1.8, 1.0)
        self.thickness_tip = _clamp(self.thickness_tip, 0.5, 1.8, 1.0)
        self.rake_root = _clamp(self.rake_root, -0.15, 0.15, 0.0)
        self.rake_tip = _clamp(self.rake_tip, -0.15, 0.15, 0.0)
        self.sweep_root = _clamp(self.sweep_root, -0.15, 0.15, 0.0)
        self.sweep_tip = _clamp(self.sweep_tip, -0.15, 0.15, 0.0)
        self.skew_root = _clamp(self.skew_root, -15.0, 15.0, 0.0)
        self.skew_tip = _clamp(self.skew_tip, -15.0, 15.0, 0.0)
        self.precone_deg = _clamp(self.precone_deg, -15.0, 15.0, 0.0)

    def model_dump(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ForwardDesignRequest:
    diameter_m: float = 0.45
    blade_count: int = 3
    pitch_m: float = 0.25
    rpm: float = 4000.0
    altitude_m: float = 500.0
    prop_type: str = "electric"
    rotor_config: str = "single"
    coaxial_spacing_m: float = 0.15
    airfoil: str = "auto"
    name: str = ""
    advanced: AdvancedOptions = field(default_factory=AdvancedOptions)
    shape: ShapeOptions = field(default_factory=ShapeOptions)

    def __post_init__(self) -> None:
        if isinstance(self.advanced, dict):
            valid = {k: v for k, v in self.advanced.items() if k in AdvancedOptions.__dataclass_fields__}
            self.advanced = AdvancedOptions(**valid)
        if isinstance(self.shape, dict):
            valid = {k: v for k, v in self.shape.items() if k in ShapeOptions.__dataclass_fields__}
            self.shape = ShapeOptions(**valid)
        self.diameter_m = _clamp(self.diameter_m, 0.03, 3.0, 0.45)
        self.blade_count = int(_clamp(self.blade_count, 2, 12, 3))
        self.pitch_m = _clamp(self.pitch_m, 0.01, 2.0, 0.25)
        self.rpm = _clamp(self.rpm, 100.0, 35000.0, 4000.0)
        self.altitude_m = _clamp(self.altitude_m, -500.0, 11000.0, 500.0)
        self.coaxial_spacing_m = _clamp(self.coaxial_spacing_m, 0.01, 2.0, 0.15)
        if str(self.prop_type).lower() not in ("electric", "fuel", "helicopter"):
            self.prop_type = "electric"
        if str(self.rotor_config).lower() not in ("single", "coaxial"):
            self.rotor_config = "single"

    def model_dump(self) -> dict[str, Any]:
        return {
            "prop_type": self.prop_type,
            "rotor_config": self.rotor_config,
            "coaxial_spacing_m": self.coaxial_spacing_m,
            "airfoil": self.airfoil,
            "diameter_m": self.diameter_m,
            "blade_count": self.blade_count,
            "pitch_m": self.pitch_m,
            "altitude_m": self.altitude_m,
            "rpm": self.rpm,
            "name": self.name,
            "advanced": self.advanced.model_dump(),
            "shape": self.shape.model_dump(),
        }


__all__ = ["AdvancedOptions", "ShapeOptions", "ForwardDesignRequest"]
