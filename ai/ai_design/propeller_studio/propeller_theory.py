"""螺旋桨理论公式、设计准则与中文知识块（T4）。

本模块只放**纯函数**（无 I/O、无 OpenVSP 依赖），供：
- ``app/ai_agent.py`` 的离线规则模式与工具循环使用；
- 测试与其他模块快速估算。

约定：所有长度用米(m)、质量用千克(kg)、速度 m/s、转速 rpm（函数内部换算为 rev/s），
系数按国际单位制定义：

- 实度 ``sigma = (B/pi) * ∫ (c/R) d(r/R)``
- 前进比 ``J = V / (n D)``，n = rpm/60（rev/s）
- ``CT = T/(rho n^2 D^4)``，``CQ = Q/(rho n^2 D^5)``，
  ``CP = P/(rho n^3 D^5) = 2*pi*CQ``
- 效率 ``eta = J*CT/CP``（悬停 J=0 时 eta=0，用 FOM 评价）
- 悬停理想功率（动量理论） ``P_ideal = T^(3/2)/sqrt(2 rho A)``
- ``FOM = P_ideal / P_shaft``
- 3/4R 桨距角 ``Beta34 = atan(pitch / (2*pi*0.75*R))``
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

#: 海平面标准大气（仅本模块公式缺省值；精确 ISA 以 app/air.py 为准）
RHO_SEA_LEVEL = 1.225
SOUND_SPEED_SEA_LEVEL = 340.29
MU_SEA_LEVEL = 1.789e-5

#: OpenVSP 螺旋桨活动因子 AF 与弦长分布积分量的标准比例系数（10^5/16 = 6250.0）。
AF_INTEGRAL_COEFF = 6250.0
#: AF 与几何实度的经验比例（实测 AF≈115.1 ↔ sigma≈0.3154）。
AF_TO_SOLIDITY = 365.0


# --------------------------------------------------------------------------- 基础几何
def pitch_to_beta34(pitch_m: float, radius_m: float) -> float:
    """由 3/4R 几何螺距反算 Beta34（度）。

    ``Beta34 = atan(pitch_m / (2*pi*0.75*R))``
    """
    radius = float(radius_m)
    if radius <= 0:
        raise ValueError("radius_m 必须 > 0")
    return math.degrees(math.atan(float(pitch_m) / (2.0 * math.pi * 0.75 * radius)))


def beta34_to_pitch(beta34_deg: float, radius_m: float) -> float:
    """由 Beta34（度）反算 3/4R 几何螺距（m）。"""
    radius = float(radius_m)
    if radius <= 0:
        raise ValueError("radius_m 必须 > 0")
    return math.tan(math.radians(float(beta34_deg))) * 2.0 * math.pi * 0.75 * radius


def pitch_ratio(pitch_m: float, diameter_m: float) -> float:
    """桨距比 P/D（无量纲）。"""
    if float(diameter_m) <= 0:
        raise ValueError("diameter_m 必须 > 0")
    return float(pitch_m) / float(diameter_m)


def disk_area(diameter_m: float) -> float:
    """桨盘面积 pi*R^2 (m^2)。"""
    radius = float(diameter_m) / 2.0
    return math.pi * radius * radius


def tip_speed(rpm: float, radius_m: float) -> float:
    """叶尖线速度 omega*R (m/s)。"""
    omega = 2.0 * math.pi * float(rpm) / 60.0
    return omega * float(radius_m)


def tip_mach(rpm: float, radius_m: float,
             sound_speed_ms: float = SOUND_SPEED_SEA_LEVEL) -> float:
    """叶尖马赫数 = 叶尖线速度 / 声速。"""
    if float(sound_speed_ms) <= 0:
        raise ValueError("sound_speed_ms 必须 > 0")
    return tip_speed(rpm, radius_m) / float(sound_speed_ms)


def advance_ratio(vinf_ms: float, rpm: float, diameter_m: float) -> float:
    """前进比 J = V / (n*D)，n=rpm/60。悬停（V=0）时 J=0。"""
    diameter = float(diameter_m)
    if diameter <= 0:
        raise ValueError("diameter_m 必须 > 0")
    n = float(rpm) / 60.0
    if n <= 0:
        raise ValueError("rpm 必须 > 0")
    return float(vinf_ms) / (n * diameter)


def bpf_hz(rpm: float, blade_count: int) -> float:
    """叶片通过频率 BPF = n*B (Hz)。"""
    return float(rpm) / 60.0 * float(blade_count)


# --------------------------------------------------------------------------- 离散积分
def _trapz(y: Sequence[float], x: Sequence[float]) -> float:
    """梯形积分（纯 Python，避免 numpy 硬依赖）。"""
    if len(y) != len(x) or len(y) < 2:
        return 0.0
    total = 0.0
    for i in range(1, len(x)):
        dx = float(x[i]) - float(x[i - 1])
        total += 0.5 * (float(y[i]) + float(y[i - 1])) * dx
    return total


def solidity(chords: Iterable[float], radii: Iterable[float],
             blade_count: float = 1.0) -> float:
    """几何实度 sigma = (B/pi) * ∫ (c/R) d(r/R)。

    参数
    ----
    chords : 各剖面弦长（与 radii 同长，单位可任意，但需与 radii 一致）
    radii  : 各剖面半径（递增，末项视为叶尖 R）
    blade_count : 叶片数 B（默认 1，此时返回"单叶"实度；整桨实度再乘 B）
    """
    c = [float(v) for v in chords]
    r = [float(v) for v in radii]
    if len(c) != len(r) or len(c) < 2:
        return 0.0
    radius = r[-1]
    if radius <= 0:
        return 0.0
    x = [ri / radius for ri in r]
    y = [ci / radius for ci in c]
    integral = _trapz(y, x)
    return max(0.0, float(blade_count) / math.pi * integral)


def chord_mean_from_solidity(sigma: float, diameter_m: float,
                             blade_count: float) -> float:
    """由实度反算等效平均弦长：c_mean ≈ sigma*pi*R/B。"""
    if float(blade_count) <= 0:
        raise ValueError("blade_count 必须 > 0")
    radius = float(diameter_m) / 2.0
    return float(sigma) * math.pi * radius / float(blade_count)


def activity_factor(chords: Iterable[float], radii: Iterable[float],
                    diameter_m: float) -> float:
    """由弦长分布估算活动因子 AF。

    ``AF ≈ 6250 * ∫_{0.2}^{1} (c/D)*(r/R)^3 d(r/R)``
    （OpenVSP 的 AF 为连续曲线积分量，这里用于离线粗估）
    """
    c = [float(v) for v in chords]
    r = [float(v) for v in radii]
    diameter = float(diameter_m)
    if diameter <= 0 or len(c) != len(r) or len(c) < 2:
        return 0.0
    radius = diameter / 2.0
    xs: list[float] = []
    ys: list[float] = []
    for ci, ri in zip(c, r):
        x = ri / radius
        if x < 0.2 or x > 1.0:
            continue
        xs.append(x)
        ys.append((ci / diameter) * x ** 3)
    return max(0.0, AF_INTEGRAL_COEFF * _trapz(ys, xs))


# --------------------------------------------------------------------------- 气动系数
def ct_from_thrust(thrust_n: float, rho: float, rpm: float, diameter_m: float) -> float:
    """CT = T/(rho*n^2*D^4)。"""
    n = float(rpm) / 60.0
    denominator = float(rho) * n * n * float(diameter_m) ** 4
    if denominator <= 0:
        return 0.0
    return float(thrust_n) / denominator


def cp_from_power(power_w: float, rho: float, rpm: float, diameter_m: float) -> float:
    """CP = P/(rho*n^3*D^5)。"""
    n = float(rpm) / 60.0
    denominator = float(rho) * n ** 3 * float(diameter_m) ** 5
    if denominator <= 0:
        return 0.0
    return float(power_w) / denominator


def cq_from_torque(torque_nm: float, rho: float, rpm: float,
                   diameter_m: float) -> float:
    """CQ = Q/(rho*n^2*D^5)。"""
    n = float(rpm) / 60.0
    denominator = float(rho) * n * n * float(diameter_m) ** 5
    if denominator <= 0:
        return 0.0
    return float(torque_nm) / denominator


def power_efficiency(vinf_ms: float, thrust_n: float, shaft_power_w: float) -> float:
    """推进效率 eta = T*V / P（悬停 V=0 时恒为 0）。"""
    if float(shaft_power_w) <= 0:
        return 0.0
    return max(0.0, float(thrust_n) * float(vinf_ms) / float(shaft_power_w))


def ideal_efficiency(ct: float, cp: float, j: float) -> float:
    """理想/实际效率 eta = J*CT/CP。"""
    if float(cp) <= 0:
        return 0.0
    return max(0.0, float(j) * float(ct) / float(cp))


def disk_loading(thrust_n: float, area_m2: float) -> float:
    """盘载荷 T/A (Pa)。"""
    if float(area_m2) <= 0:
        return 0.0
    return float(thrust_n) / float(area_m2)


def hover_estimates(thrust_n: float, rho: float, area_m2: float) -> dict[str, Any]:
    """悬停动量理论估算。

    返回 induced_velocity（诱导速度）、ideal_power（理想诱导功率）、
    disk_loading（盘载荷）、power_loading（W/N）等。
    """
    thrust = max(0.0, float(thrust_n))
    rho_v = max(1e-6, float(rho))
    area = max(1e-9, float(area_m2))
    induced = math.sqrt(thrust / (2.0 * rho_v * area))
    ideal_power = thrust * induced
    return {
        "thrust_n": round(thrust, 6),
        "rho_kgm3": round(rho_v, 6),
        "area_m2": round(area, 8),
        "disk_loading_pa": round(thrust / area, 6),
        "induced_velocity_ms": round(induced, 6),
        "ideal_power_w": round(ideal_power, 6),
        "ideal_power_kw": round(ideal_power / 1000.0, 6),
        "power_loading_w_per_n": round(ideal_power / thrust, 6) if thrust > 0 else 0.0,
    }


def figure_of_merit(thrust_n: float, shaft_power_w: float, rho: float,
                    area_m2: float) -> float:
    """悬停品质因数 FOM = P_ideal/P_shaft，限制在 [0, 1.2]。"""
    if float(shaft_power_w) <= 0:
        return 0.0
    ideal = float(hover_estimates(thrust_n, rho, area_m2)["ideal_power_w"])
    return max(0.0, min(1.2, ideal / float(shaft_power_w)))


def reynolds(rho: float, speed_ms: float, chord_m: float,
             mu: float = MU_SEA_LEVEL) -> float:
    """雷诺数 Re = rho*V*c/mu。"""
    if float(mu) <= 0:
        raise ValueError("mu 必须 > 0")
    return float(rho) * float(speed_ms) * float(chord_m) / float(mu)


def section_reynolds(rho: float, rpm: float, chord_m: float,
                     r_frac: float = 0.75, radius_m: float | None = None,
                     vinf_ms: float = 0.0, mu: float = MU_SEA_LEVEL) -> float:
    """指定 r/R 剖面的合成速度雷诺数。

    切向速度 = 2*pi*rpm/60*r，r 由 radius_m*r_frac 给出；若无 radius_m 视为错误。
    """
    if radius_m is None or float(radius_m) <= 0:
        raise ValueError("radius_m 必须 > 0")
    r = float(radius_m) * float(r_frac)
    omega_r = 2.0 * math.pi * float(rpm) / 60.0 * r
    speed = math.hypot(omega_r, float(vinf_ms))
    return reynolds(rho, speed, chord_m, mu=mu)


# --------------------------------------------------------------------------- 快估几何
def estimate_geometry(diameter_m: float, blade_count: int, pitch_m: float,
                      af: float = 115.0, cli: float = 0.54) -> dict[str, Any]:
    """离线/建模核心未就绪时的螺旋桨几何快估（供 create_propeller 工具降级用）。

    实度按 ``sigma ≈ AF/365``（实测拟合）估算，平均弦长 ``c ≈ sigma*pi*R/B``，
    最大弦长取 ``1.22*c_mean``（典型根部加宽）。不代替 OpenVSP 的真实弦长分布。
    """
    diameter = float(diameter_m)
    blades = int(blade_count)
    radius = diameter / 2.0
    sigma = max(0.05, min(0.9, float(af) / AF_TO_SOLIDITY))
    c_mean = chord_mean_from_solidity(sigma, diameter, blades)
    return {
        "diameter_m": round(diameter, 6),
        "radius_m": round(radius, 6),
        "blade_count": blades,
        "pitch_m": round(float(pitch_m), 6),
        "pitch_ratio_p_d": round(pitch_ratio(pitch_m, diameter), 5),
        "beta34_deg": round(pitch_to_beta34(pitch_m, radius), 4),
        "af": round(float(af), 4),
        "cli": round(float(cli), 4),
        "solidity_est": round(sigma, 5),
        "chord_mean_m": round(c_mean, 6),
        "chord_max_est_m": round(c_mean * 1.22, 6),
        "disk_area_m2": round(disk_area(diameter), 6),
        "source": "theory_estimate",
    }


#: 供 system prompt 的中文知识块（动量/叶素理论、AF/CLi/Beta34 设计法、设计准则与 VLM 局限）。
PROPELLER_KNOWLEDGE = """【螺旋桨设计领域知识（OpenVSP PROP + VSPAero 平台）】

一、设计输入与派生量
1. 主要输入：直径 D、叶片数 B、3/4R 几何螺距 pitch（对应 Beta34）、转速 rpm、海拔 altitude、
   前进速度 V（悬停为 0），以及 OpenVSP 的活动因子 AF、积分设计升力系数 CLi。
2. Beta34 = atan(pitch / (2*pi*0.75*R))，即 3/4 半径处桨叶截面的几何桨距角（度）。
   扭转分布 + Feather 角与 Beta34 共同决定各剖面安装角。
3. 桨距比 P/D = pitch/D，常用 0.6–1.4；悬停优先 0.6–0.9，巡航/高速优先 1.0–1.4。
4. 实度 sigma = (B/pi)∫(c/R)d(r/R)，典型 0.10–0.40；AF 是弦长分布的积分量
   （AF = 6250∫(c/D)(r/R)^3 d(r/R)），AF 越大弦长/实度越大。
5. CLi（积分设计升力系数）控制设计升力水平/翼型弯度选择，典型 0.4–0.7；
   悬停小桨取 0.5–0.6，高速桨可略低。OpenVSP 由 AF/CLi/Beta34 反算弦长与扭转分布。

二、动量理论与叶素理论（BEMT）
1. 悬停动量理论：T = 2*rho*A*v_i^2 ⇒ v_i = sqrt(T/(2*rho*A))，理想诱导功率
   P_ideal = T*v_i = T^1.5/sqrt(2*rho*A)；盘载荷 = T/A，功率载荷 = T/P。
2. 品质因数 FOM = P_ideal/P_shaft；小螺旋桨悬停典型 0.5–0.75，VLM/panel 无粘解
   不計型阻与粘性损失，FOM 往往偏高（>0.8 需警惕），不能当作试验值。
3. 叶素理论：每个剖面 dT = 0.5*rho*W^2*c*B*(Cl*cos(phi)-Cd*sin(phi))dr，
   dQ = 0.5*rho*W^2*c*B*(Cl*sin(phi)+Cd*cos(phi))*r*dr，W 为合成速度，
   phi = atan(V/(omega*r)) 为入流角。低 Re 下 Cd 显著增大、Clmax 降低。
4. 系数定义（统一 SI）：J=V/(nD)，CT=T/(rho n^2 D^4)，CQ=Q/(rho n^2 D^5)，
   CP=P/(rho n^3 D^5)=2*pi*CQ，eta=J*CT/CP；悬停 J=0、eta=0，只能用 FOM 评价。
   悬停系数常记 CT_H、CP_H、CQ_H（VSPAero .rotor.1 中的 *_H 列）。

三、叶尖马赫与低雷诺数
1. 叶尖速度 V_tip = 2*pi*rpm/60*R，叶尖 Mach = V_tip/a（a 为当地声速）。
2. 设计上限：Mach_tip < 0.7（噪声/压缩性），工程常用 0.4–0.6；超过 0.7 需降低 rpm
   或减小直径。CT 会随叶尖 Mach 下降。
3. 小螺旋桨剖面 Re = rho*W*c/mu 常在 3e4–3e5，属低 Re 范围：升阻比低、
   层流分离/转捩敏感；优先薄翼型（NACA 44xx/64xx、Eppler 系列，t/c 8–12%），
   避免过大弯度导致低 Re 下前缘分离。

四、叶数与盘载荷
1. 叶数增加：同直径同实度下单叶载荷降低、噪声/脉动下降，但效率略降（每增 2 叶约 1–3%），
   悬停推力更平稳；B=2–3 效率最高，B=4–6 常用于无人机/涵道/大推力场景。
2. 盘载荷：小型无人机悬停约 200–1500 Pa，重载/涵道可更高；盘载荷过高会降低 FOM
   并增大下洗与噪声。功率载荷（N/kW）用于快速评估动力匹配。
3. 转速选择：由电机 KV/电压与目标推力反推；先保证叶尖 Mach 与结构强度，再看效率。

五、OpenVSP PROP 建模要点
1. Propeller 几何类型：Design 参数 Diameter、NumBlade、Beta34、AF、CLi、Feather、
   Precone、PropMode；OpenVSP 按 AF/CLi/Beta34 生成连续弦长/扭转曲线。
2. 半径分数 r/R 从 Hub 到 Tip 分布剖面（XSec）；AF 积分下限 AFLimit 常用 0.2R。
3. 圆柱投影 CylindricalSectionsFlag 用于涵道桨（有限叶尖间隙），自由桨一般关闭。
4. 桨轴朝向、旋转方向（RVec/OVec）、Omega 由 .groups 运动文件驱动 VSPAero 非定常计算；
   悬停用 FromSteadyState=1 + HoverRampFlag=1 起步更稳定。

六、VSPAero 能力边界（结果判读）
1. VLM/厚面 panel 为无粘势流：不計粘性阻力、不预测失速/分离，扭矩/功率通常偏乐观，
   FOM/效率偏高；可用于趋势对比、相对优选的工程评估，不能替代 CFD/试验。
2. 非定常时间步需足够细（每圈 ≥20 步、1–3 圈）；关注 last_rev_delta_pct /
   periodic_ok，收敛差时先增圈数/步数或降 wake_iters 再解读数值。
3. 无涵道内流、强桨-机身干扰、跨声速叶尖等场景结果可信度低，需在报告中注明。
4. 结果合理性复核：P ≈ Omega*Q；CT = T/(rho n^2 D^4)；CP = 2*pi*CQ；
   FOM = CT_H^1.5/(CP_H*sqrt(2)) 应与解析值一致；数值异常（NaN/负推力）先查
   时间步、转速/来流方向、RVec 轴设置。

七、工程判据（起点而非硬约束）
- 叶尖 Mach < 0.7；实度 0.10–0.40；桨距比 0.6–1.4；FOM 0.5–0.75（无粘解偏高）；
- 悬停盘载荷 200–1500 Pa；BPF = rpm/60*B 用于噪声/振动评估；
- 用户明确给出的参数优先，不得为满足经验规则擅自改动；冲突时保留用户值并报告风险。
"""


#: 内置设计准则（list_design_rules 工具返回；供 LLM 按需查询）。
DEFAULT_DESIGN_RULES: list[dict[str, Any]] = [
    {
        "id": "RULE-P01",
        "category": "桨距",
        "level": "P0",
        "title": "3/4R 桨距角与桨距",
        "rule": "Beta34 = atan(pitch/(2*pi*0.75*R))；桨距比 P/D 常用 0.6–1.4。",
        "typical": "悬停 0.6–0.9；巡航 1.0–1.4",
        "note": "P/D 过小推力不足，过大则低前进比下桨叶失速、效率下降。",
    },
    {
        "id": "RULE-P02",
        "category": "桨距",
        "level": "P1",
        "title": "Beta34 与悬停/巡航匹配",
        "rule": "悬停为主的桨取较小 Beta34；巡航为主的桨取较大 Beta34，并核对设计点 J。",
        "typical": "小型无人机悬停桨 Beta34 ≈ 15–30°",
        "note": "Beta34 改变扭转整体偏置，需与 AF/CLi 一起调整。",
    },
    {
        "id": "RULE-S01",
        "category": "实度",
        "level": "P0",
        "title": "实度范围",
        "rule": "sigma = (B/pi)∫(c/R)d(r/R)，实度过低则载荷集中、过高则阻力/干扰增大。",
        "typical": "0.10–0.40",
        "note": "AF 与实度近似成正比（AF≈365*sigma 量级），调整 AF 会同时改变弦长。",
    },
    {
        "id": "RULE-S02",
        "category": "实度",
        "level": "P1",
        "title": "AF / CLi 设计法",
        "rule": "AF 控制弦长/实度大小，CLi 控制设计升力水平；两者与 Beta34 共同决定桨叶形状。",
        "typical": "AF 80–200；CLi 0.4–0.7",
        "note": "OpenVSP 的 AF/CLi/Solidity 为派生量，手工改弦长曲线会联动变化。",
    },
    {
        "id": "RULE-B01",
        "category": "叶数",
        "level": "P0",
        "title": "叶片数选择",
        "rule": "效率优先选 2–3 叶；推力/紧凑/低脉动选 4–6 叶；叶数增加效率略降。",
        "typical": "2–6（本软件 2–12）",
        "note": "同直径下叶数增加可降低单叶载荷与噪声，但实度/阻力增大。",
    },
    {
        "id": "RULE-M01",
        "category": "叶尖马赫",
        "level": "P0",
        "title": "叶尖马赫数限制",
        "rule": "Mach_tip = 2*pi*rpm/60*R/a，应 < 0.7。",
        "typical": "0.4–0.6",
        "note": "超过 0.7 出现压缩性损失与强噪声；可通过降 rpm 或减直径解决。",
    },
    {
        "id": "RULE-D01",
        "category": "盘载荷",
        "level": "P1",
        "title": "悬停盘载荷",
        "rule": "盘载荷 = T/(pi*R^2)，过高会降低 FOM、增噪声与下洗。",
        "typical": "200–1500 Pa（小型无人机）",
        "note": "涵道/重载可更高，但需 CFD/试验校核。",
    },
    {
        "id": "RULE-E01",
        "category": "效率",
        "level": "P1",
        "title": "品质因数 FOM",
        "rule": "FOM = P_ideal/P_shaft，P_ideal = T^1.5/sqrt(2*rho*A)。",
        "typical": "0.5–0.75（无粘 VLM 结果偏高）",
        "note": "FOM>0.8 时检查是否未計粘性损失或单位/系数换算错误。",
    },
    {
        "id": "RULE-E02",
        "category": "效率",
        "level": "P1",
        "title": "巡航效率",
        "rule": "eta = J*CT/CP；悬停 J=0 时 eta=0，用 FOM 评价。",
        "typical": "0.6–0.85（设计点）",
        "note": "巡航桨应选择接近设计 J 的工况评估，不要用悬停结果代替。",
    },
    {
        "id": "RULE-R01",
        "category": "雷诺数",
        "level": "P1",
        "title": "低雷诺数翼型",
        "rule": "0.75R 剖面 Re = rho*W*c/mu，小桨常在 3e4–3e5。",
        "typical": "低 Re 翼型 t/c 8–12%（NACA 44xx/64xx、Eppler）",
        "note": "低 Re 下升阻比下降、转捩敏感，避免大弯度/过厚翼型。",
    },
    {
        "id": "RULE-V01",
        "category": "求解器",
        "level": "P0",
        "title": "VLM/panel 无粘局限",
        "rule": "VSPAero 不预测粘性阻力、失速/分离；功率/扭矩偏乐观，仅作趋势评估。",
        "typical": "用于方案对比与相对优选",
        "note": "报告中必须注明无粘假设与未計型阻；关键设计需 CFD/风洞校核。",
    },
    {
        "id": "RULE-V02",
        "category": "求解器",
        "level": "P0",
        "title": "非定常收敛与时间步",
        "rule": "每圈 ≥20 步、≥1 圈；检查 last_rev_delta_pct 与周期性。",
        "typical": "20–36 步/圈，1–3 圈",
        "note": "时间步过粗会低估推力峰值、周期波动失真。",
    },
    {
        "id": "RULE-C01",
        "category": "一致性",
        "level": "P0",
        "title": "物理量一致性复核",
        "rule": "P≈Omega*Q；CT=T/(rho n^2 D^4)；CP=2*pi*CQ；FOM 用解析式复算。",
        "typical": "相对误差 < 2%",
        "note": "不一致时优先检查单位（rpm vs rad/s）、D vs R、rho 与参考面积。",
    },
    {
        "id": "RULE-C02",
        "category": "一致性",
        "level": "P1",
        "title": "用户输入优先",
        "rule": "用户明确给出的 D/B/pitch/rpm/海拔优先；经验规则只作起点与风险提示。",
        "typical": "-",
        "note": "规则冲突时保留用户值，在总结/报告中说明风险，不擅自改参数。",
    },
]


def list_design_rules(category: str | None = None, level: str | None = None,
                      query: str | None = None) -> dict[str, Any]:
    """筛选 DEFAULT_DESIGN_RULES（供 list_design_rules 工具使用）。"""
    rules = list(DEFAULT_DESIGN_RULES)
    if category:
        key = str(category).strip().lower()
        rules = [r for r in rules
                 if key in str(r.get("category", "")).lower()
                 or key in str(r.get("id", "")).lower()]
    if level:
        key = str(level).strip().upper()
        rules = [r for r in rules if str(r.get("level", "")).upper() == key]
    if query:
        key = str(query).strip().lower()
        rules = [r for r in rules
                 if key in str(r).lower()]
    return {"ok": True, "count": len(rules), "rules": rules}
