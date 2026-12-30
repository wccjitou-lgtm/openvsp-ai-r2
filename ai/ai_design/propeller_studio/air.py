"""国际标准大气 ISA（International Standard Atmosphere）。

契约（MVP_架构与接口契约.md §6.1）::

    def atmosphere(altitude_m: float) -> dict:
        # {"rho":..., "temperature_k":..., "pressure_pa":..., "sound_speed_ms":..., "mu":...}

实现说明
--------
* 对流层（0 ~ 11 000 m）采用 ISA 线性温度递减模型：
  T = T0 - L·h,  p = p0·(T/T0)^(g/(R·L)),  rho = p/(R·T)
* ``-500 m ~ 0 m``：ISA 在负高度仍有定义（温度高于海平面），直接沿用同一公式
  （不引入额外的"地下大气"分支，避免与 0 m 处不连续）。
* 高度先按 ``-500 m ~ 11 000 m`` 截断，超出部分取边界值（契约输入范围即为该区间）。
* 声速 a = sqrt(gamma·R·T)；粘性系数 mu 用 Sutherland 公式（空气，S=110.4 K）。
* 全部使用 SI 单位：m, K, Pa, kg/m³, m/s, Pa·s。

纯函数、无第三方依赖，可被 server / 报告 / AI 工具自由调用。
"""
from __future__ import annotations

import math
from typing import Any

# ---------------------------------------------------------------- ISA 常数
T0_K = 288.15                 # 海平面标准温度 K
P0_PA = 101325.0              # 海平面标准压力 Pa
RHO0_KGM3 = 1.225             # 海平面标准密度 kg/m³
LAPSE_K_PER_M = 0.0065        # 温度递减率 K/m
G0_MPS2 = 9.80665             # 标准重力加速度 m/s²
R_AIR = 287.05287             # 干空气气体常数 J/(kg·K)
GAMMA = 1.4                   # 比热比
ALT_MIN_M = -500.0
ALT_MAX_M = 11000.0           # 对流层顶（本实现上限）

# Sutherland 公式（空气）
MU0_PAS = 1.7894e-5           # 288.15 K 时动力粘度 Pa·s
SUTHERLAND_K = 110.4          # Sutherland 常数 K


def clamp_altitude(altitude_m: float = 0.0) -> float:
    """把海拔截断到 ISA 实现的有效范围 [-500, 11000] m。"""
    try:
        h = float(altitude_m)
    except (TypeError, ValueError):
        h = 0.0
    if not math.isfinite(h):
        h = 0.0
    return max(ALT_MIN_M, min(ALT_MAX_M, h))


def atmosphere(altitude_m: float = 0.0) -> dict[str, Any]:
    """返回给定海拔的标准大气参数（SI）。

    参数
    ----
    altitude_m : 几何海拔 [m]，允许 -500 ~ 11 000（超出截断）。

    返回
    ----
    dict::

        {
          "altitude_m": float,        # 实际使用（截断后）的海拔
          "rho": float,               # 密度 kg/m³  （契约键名）
          "density_kgm3": float,      # 同上（兼容别名）
          "temperature_k": float,     # 温度 K
          "pressure_pa": float,       # 压力 Pa
          "sound_speed_ms": float,    # 声速 m/s
          "mu": float,                # 动力粘度 Pa·s（契约键名）
          "kinematic_viscosity": float,  # 运动粘度 m²/s = mu/rho（附加）
        }
    """
    h = clamp_altitude(altitude_m)

    temperature_k = T0_K - LAPSE_K_PER_M * h
    # 对流层压力比（等温/线性递减的位势高度公式）
    pressure_pa = P0_PA * (temperature_k / T0_K) ** (G0_MPS2 / (R_AIR * LAPSE_K_PER_M))
    rho = pressure_pa / (R_AIR * temperature_k)
    sound_speed_ms = math.sqrt(GAMMA * R_AIR * temperature_k)
    # Sutherland 粘性
    mu = MU0_PAS * (temperature_k / T0_K) ** 1.5 * (T0_K + SUTHERLAND_K) / (temperature_k + SUTHERLAND_K)

    return {
        "altitude_m": h,
        "rho": rho,
        "density_kgm3": rho,
        "temperature_k": temperature_k,
        "pressure_pa": pressure_pa,
        "sound_speed_ms": sound_speed_ms,
        "mu": mu,
        "kinematic_viscosity": mu / rho,
    }


# ---------------------------------------------------------------- 便捷派生
def derive_conditions(
    *,
    altitude_m: float = 0.0,
    rpm: float,
    diameter_m: float,
    vinf_ms: float = 0.0,
    chord_75r_m: float | None = None,
) -> dict[str, Any]:
    """由输入条件派生契约 §5.2 的 ``conditions`` 字典。

    - ``tip_speed = 2π·rpm/60·R``
    - ``tip_mach = tip_speed / a``
    - ``advance_ratio = Vinf / (n·D)``
    - ``reynolds_75r = rho·V_75R·c_75R / mu``（c_75R 缺省 R/8，V_75R 取 0.75·tip_speed 与 Vinf 合成）

    注意：这是"报告口径"的派生量；VSPAero 的参考量（Vref/Mref/ReCref）在
    :mod:`app.openvsp_core` 中单独计算。
    """
    atm = atmosphere(altitude_m)
    D = max(float(diameter_m), 1e-6)
    R = D / 2.0
    n = max(float(rpm), 0.0) / 60.0          # rps
    omega = 2.0 * math.pi * n                # rad/s
    tip_speed = omega * R
    a = atm["sound_speed_ms"]
    vinf = max(float(vinf_ms or 0.0), 0.0)
    c_ref = float(chord_75r_m) if chord_75r_m else R / 8.0
    v75 = math.hypot(0.75 * tip_speed, vinf)
    reynolds_75r = atm["rho"] * v75 * c_ref / atm["mu"] if atm["mu"] > 0 else 0.0
    advance_ratio = vinf / (n * D) if n > 0 else 0.0
    return {
        "altitude_m": atm["altitude_m"],
        "rho_kgm3": atm["rho"],
        "temperature_k": atm["temperature_k"],
        "pressure_pa": atm["pressure_pa"],
        "sound_speed_ms": a,
        "mu_pas": atm["mu"],
        "rpm": float(rpm),
        "vinf_ms": vinf,
        "diameter_m": D,
        "radius_m": R,
        "omega_rads": omega,
        "tip_speed_ms": tip_speed,
        "tip_mach": tip_speed / a if a > 0 else 0.0,
        "advance_ratio": advance_ratio,
        "reynolds_75r": reynolds_75r,
    }


if __name__ == "__main__":  # 手动核对 ISA 表
    for alt in (-500, 0, 500, 1000, 3000, 5000, 11000):
        atm = atmosphere(alt)
        print(f"h={alt:>7} m  T={atm['temperature_k']:8.3f} K  p={atm['pressure_pa']:11.2f} Pa  "
              f"rho={atm['rho']:7.5f} kg/m3  a={atm['sound_speed_ms']:8.3f} m/s  mu={atm['mu']:.3e}")
