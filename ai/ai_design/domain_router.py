# -*- coding: utf-8 -*-
"""OpenVSP-R2 三领域统一路由（整机飞行器 / 螺旋桨 / 翼型）。

优先级：
1. 显式配置 ``config.domain``（``aircraft`` / ``propeller`` / ``airfoil``）直接生效；
2. ``config.domain == "auto"`` 时按自然语言意图与上传附件扩展名精准判定，确保：
   - 提及“电动螺旋桨推进”或“使用 NACA2412 翼型”的整机设计需求绝不误判离整机通道；
   - 明确设计/反推/优化螺旋桨或共轴双桨时进入 ``propeller`` 工作室；
   - 明确分析/修型/筛选/PARSEC 优化翼型（或仅上传 `.dat` 翼型）时进入 ``airfoil`` 工作室。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

VALID_DOMAINS = ("auto", "aircraft", "propeller", "airfoil")
DOMAIN_LABELS = {
    "auto": "自动识别",
    "aircraft": "整机飞行器",
    "propeller": "螺旋桨设计",
    "airfoil": "翼型设计",
}

_EXPLICIT_PROP_DESIGN_RE = re.compile(
    r"(?:设计|反推|优化|计算|分析|生成|匹配|建模)[^，。；\n]{0,18}(?:螺旋桨|共轴双桨|对转桨|推进桨|电动桨|油动桨|直升机桨|旋翼|桨叶)"
    r"|(?:螺旋桨|共轴双桨|电动桨|油动桨|直升机桨)[^，。；\n]{0,12}(?:设计|反推|优化|分析|计算|建模|参数)"
    r"|(?:桨距|叶数|\d+\s*叶|共轴间距|盘载荷|悬停品质|(?<![A-Za-z0-9])FOM(?![A-Za-z0-9])|(?<![A-Za-z0-9])propeller(?![A-Za-z0-9]))",
    re.IGNORECASE,
)

# 描述整机动力/类型修饰语，如“电动螺旋桨无人机”“采用螺旋桨的无人机”“螺旋桨推进”
_PROP_AS_AIRCRAFT_MODIFIER_RE = re.compile(
    r"(?:采用|使用|配备|搭载|装有|带)?(?:电动|油动|活塞|涡桨|推进)?(?:螺旋桨|双桨|多桨)(?:推进|动力|驱动)?(?:的)?(?:固定翼|无人机|飞行器|布局)"
    r"|(?:电动|油动|活塞|涡桨|推进)?(?:螺旋桨|双桨|多桨)(?:推进|动力|驱动)",
    re.IGNORECASE,
)

_EXPLICIT_AIRFOIL_DESIGN_RE = re.compile(
    r"(?:设计|优化|修型|修改|分析|计算|筛选|挑选|生成|评估|反设计|替换)[^，。；\n]{0,14}(?:翼型|剖面|(?<![A-Za-z0-9])airfoil(?![A-Za-z0-9]))"
    r"|(?:翼型|(?<![A-Za-z0-9])airfoil(?![A-Za-z0-9]))[^，。；\n]{0,12}(?:设计|优化|修型|修改|分析|极线|极曲线|筛选|选型|报告)"
    r"|(?:(?<![A-Za-z0-9])XFOIL(?![A-Za-z0-9])|(?<![A-Za-z0-9])PARSEC(?![A-Za-z0-9])|UIUC\s*翼型库|后缘缝隙|前缘半径|前缘襟翼|后缘襟翼)",
    re.IGNORECASE,
)

_STRONG_AIRCRAFT_RE = re.compile(
    r"(?:无人机|飞行器|固定翼|飞翼布局|飞翼无人机|鸭翼布局|鸭翼无人机|串列翼|V\s*尾布局|常规布局|靶机|侦察机|巡飞弹)"
    r"|(?:最大起飞重量|起飞重量|(?<![A-Za-z0-9])MTOW(?![A-Za-z0-9])|静稳定裕度|翼展不超过|展弦比|平尾|垂尾|机身长度|机身直径|机翼面积|巡航速度)",
    re.IGNORECASE,
)

_RPM_OR_THRUST_PROP_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*rpm(?![A-Za-z0-9])|转速\s*\d+|目标推力|推力\s*\d+(?:\.\d+)?\s*(?:N|kgf|gf)|浆距|桨距)",
    re.IGNORECASE,
)


def resolve_domain(
    prompt: str,
    explicit_domain: str | None = None,
    *,
    attachments: list[str] | None = None,
    case_model: str | None = None,
    parent_domain: str | None = None,
) -> tuple[str, str]:
    """返回 ``(domain, reason)``，domain 必为 ``aircraft`` / ``propeller`` / ``airfoil`` 之一。"""
    dom = str(explicit_domain or "auto").strip().lower()
    if dom in ("aircraft", "propeller", "airfoil"):
        return dom, f"显式指定领域: {DOMAIN_LABELS[dom]}"
    if parent_domain in ("aircraft", "propeller", "airfoil"):
        return parent_domain, f"继承上一轮设计领域: {DOMAIN_LABELS[parent_domain]}"

    text = str(prompt or "").strip()
    atts = [Path(str(p)) for p in (attachments or []) if p]
    if case_model:
        atts.append(Path(str(case_model)))
    has_dat = any(p.suffix.lower() in (".dat", ".af") for p in atts)
    has_aircraft = bool(_STRONG_AIRCRAFT_RE.search(text))
    # 剔除“电动螺旋桨无人机/螺旋桨推进”类整机修饰短语后再判断是否为螺旋桨专项设计
    text_no_prop_mod = _PROP_AS_AIRCRAFT_MODIFIER_RE.sub("", text)
    explicit_prop = bool(_EXPLICIT_PROP_DESIGN_RE.search(text_no_prop_mod))
    explicit_af = bool(_EXPLICIT_AIRFOIL_DESIGN_RE.search(text))
    has_prop_metrics = bool(_RPM_OR_THRUST_PROP_RE.search(text))

    # 1) 明确的“为整机匹配/挂载螺旋桨”或“为整机优化/替换翼型”（不跨句贪婪匹配）
    if explicit_prop and (
        not has_aircraft
        or re.search(
            r"(?:匹配|挂载|设计|优化|反推)[^，。；\n]{0,18}(?:螺旋桨|共轴双桨|推进桨|电动桨|油动桨|桨叶)",
            text_no_prop_mod,
        )
    ):
        return "propeller", "自动识别为螺旋桨设计任务"

    if explicit_af and (
        not has_aircraft
        or re.search(
            r"(?:优化|替换)[^，。；\n]{0,8}翼型|修型|(?<![A-Za-z0-9])XFOIL(?![A-Za-z0-9])|(?<![A-Za-z0-9])PARSEC(?![A-Za-z0-9])|翼型分析|翼型筛选",
            text,
            re.IGNORECASE,
        )
    ):
        return "airfoil", "自动识别为翼型设计/XFOIL 分析任务"

    # 2) 无强整机词但含 RPM/桨距/目标推力等典型螺旋桨参数
    if has_prop_metrics and not has_aircraft:
        return "propeller", "检测到转速/桨距/目标推力等螺旋桨参数"

    # 3) 仅上传了 .dat 翼型文件且未描述整机/螺旋桨
    if has_dat and not has_aircraft and not explicit_prop:
        return "airfoil", "检测到上传 .dat 翼型文件"

    return "aircraft", "默认整机飞行器设计通道"


__all__ = ["VALID_DOMAINS", "DOMAIN_LABELS", "resolve_domain"]
