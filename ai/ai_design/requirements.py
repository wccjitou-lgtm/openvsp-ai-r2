# -*- coding: utf-8 -*-
"""类型化多阶段任务需求解析（MissionSpec v3，兼容 schema 2.0）。

功能：
1. 精准提取中英文混排航空工况、全航空单位归一化（m/km/mm/cm/ft、m/s/km/h/kt/Ma、kg/g/lb）；
2. 语义消歧：否定句式（“不要飞翼 / 非电动”）、V 尾 vs 主翼上反角分域、绝对设定 vs 相对增减（“展弦比增加 15%”）；
3. 多阶段任务剖面字段：起飞滑跑/起降高度、爬升率/实用升限、巡航/续航/航程、稳盘坡度/抗侧风/最大俯冲速度、跨布局对比与优化优先级；
4. 显式翼型识别与锁定（NACA 4/5/6 系及 Clark Y / SD7062 / MH / Eppler / S5010 / ZAGI / EH 等常见翼型与本机库）；
5. 区间感知一致性冲突检测与结构化澄清问题生成；
6. 支持与 Phase-0 LLM 结构化抽取结果合并（确定性单位与物理范围校验）。
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from .vsp_bridge import standard_atmosphere

SCHEMA_VERSION = "3.0"


@dataclass
class RequirementConstraint:
    id: str
    quantity: str
    operator: str
    value_si: float
    unit_si: str
    hard: bool = True
    source_quote: str = ""
    confirmed: bool = False
    unit_original: str = ""
    value_si_upper: float | None = None
    source_kind: str = "explicit_user"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "quantity": self.quantity,
            "operator": self.operator,
            "value_si": self.value_si,
            "unit_si": self.unit_si,
            "hard": self.hard,
            "source": {"kind": self.source_kind, "quote": self.source_quote},
            "confirmed": self.confirmed,
            "unit_original": self.unit_original,
        }
        if self.value_si_upper is not None:
            data["value_si_upper"] = self.value_si_upper
        return data


@dataclass
class RequirementSet:
    raw_text: str
    constraints: list[RequirementConstraint] = field(default_factory=list)
    missing_required_data: list[str] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    explicit_airfoil: str | None = None
    # ---- MissionSpec v3 扩展结构 -----------------------------------------
    intent_type: str = "new_design"  # new_design | modify_design | trade_study
    aircraft_preferences: dict[str, Any] = field(default_factory=dict)
    mission_profile: dict[str, Any] = field(default_factory=dict)
    geometry_extra: dict[str, Any] = field(default_factory=dict)
    modification_ops: list[dict[str, Any]] = field(default_factory=list)
    clarification_questions: list[str] = field(default_factory=list)

    def get(self, quantity: str) -> RequirementConstraint | None:
        for item in self.constraints:
            if item.quantity == quantity:
                return item
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "requirements_id": "mission-001",
            "intent_type": self.intent_type,
            "raw_text": self.raw_text,
            "constraints": [c.to_dict() for c in self.constraints],
            "missing_required_data": list(self.missing_required_data),
            "conflicts": list(self.conflicts),
            "assumptions": list(self.assumptions),
            "explicit_airfoil": self.explicit_airfoil,
            "aircraft_preferences": dict(self.aircraft_preferences),
            "mission_profile": dict(self.mission_profile),
            "geometry_extra": dict(self.geometry_extra),
            "modification_ops": list(self.modification_ops),
            "clarification_questions": list(self.clarification_questions),
        }


# --------------------------------------------------------------------------- #
# 单位与正则基元
# --------------------------------------------------------------------------- #
_NUMBER = r"([-+]?\d+(?:\.\d+)?)"
_POS_NUM = r"(\d+(?:\.\d+)?)"
_RANGE_SEP = r"(?:[-~～—－至到])"
_UNIT_SPEED = r"(m/s|米/秒|mps|km/h|公里/小时|kt|kts|knots?|节|ma|mach|马赫)(?![A-Za-z/])"
_UNIT_ALT = r"(km|千米|公里|ft|feet|英尺|m|米)(?![A-Za-z/])"
_UNIT_LEN = r"(mm|毫米|cm|厘米|ft|feet|英尺|m|米)(?![A-Za-z/])"
_UNIT_MASS = r"(kg|公斤|千克|lb|lbs|磅|g|克)(?![A-Za-z/])"
_UNIT_AREA = r"(m2|m²|平方米|平米|ft2|ft²)(?![A-Za-z/])"
_NEGATION_RE = re.compile(r"(?:不要|不用|非|不采用|排除|别用|切忌|避免|not\s+|no\s+|without\s+|avoid\s+)\s*$", re.IGNORECASE)

_CONFIG_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("flying_wing", ("飞翼", "无尾", "flying wing", "flying-wing", "翼身融合")),
    ("canard", ("鸭翼", "鸭式", "canard")),
    ("tandem", ("串列翼", "串列", "tandem")),
    ("vtail", ("v 尾", "v尾", "v-tail", "v tail", "v 型尾", "v型尾", "v尾翼")),
    ("conventional", ("常规尾", "常规布局", "常规固定翼", "平尾", "水平尾翼", "t 尾", "t尾", "双垂尾", "双立尾", "conventional")),
)

_TWIN_VTAIL_KEYWORDS = (
    "双垂尾", "双垂直尾翼", "双立尾", "两片垂尾", "双垂", "双尾撑",
    "twin vertical tail", "twin vtail", "two vertical tails", "twin boom",
)

_ENGINE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("EJ115", ("ej115",)),
    ("TWP50", ("twp50",)),
    ("turboprop", ("涡桨", "turboprop")),
    ("turbojet", ("涡喷", "turbojet", "喷气")),
    ("piston", ("活塞", "油动", "piston", "ic engine")),
    ("hybrid", ("油电混合", "混合动力", "hybrid")),
    ("electric", ("电动", "电机", "锂电池", "太阳能", "electric", "battery", "solar")),
)

# 常见非 NACA 翼型正则（使用 ASCII 边界，避免中文字符紧邻翼型名如“采用NACA4412翼型”被 \b 漏匹配）
_AIRFOIL_PATTERNS = (
    r"(?<![A-Za-z0-9])(NACA\s*\d{4,6})(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(Clark[\s-]*Y[A-Z0-9-]*)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(SD\s*\d{4}[A-Za-z0-9-]*)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(MH\s*\d{2,3}[A-Za-z0-9,._%-]*)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(Eppler\s*E?\d{3}[A-Za-z0-9-]*|E\d{3})(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(S\d{4}(?:-\d+)?)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(AG\s*\d{2}[A-Za-z0-9-]*)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(RG\s*\d{2}[A-Za-z0-9-]*)(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(FX\s*\d{2}-[A-Z]-\d{3})(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(ZAGI\s*\d{2})(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(EH\s*\d(?:[.,]\d)?-\d{2})(?![A-Za-z0-9])",
    r"(?<![A-Za-z0-9])(GOE\s*\d{3}|HQ\s*\d(?:[.,]\d)?/\d{1,2})(?![A-Za-z0-9])",
)


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _speed_to_ms(value: float, unit: str, altitude_m: float = 2000.0) -> float:
    u = (unit or "m/s").strip().lower()
    if u in ("km/h", "公里/小时"):
        return value / 3.6
    if u in ("kt", "kts", "knot", "knots", "节"):
        return value * 0.514444
    if u in ("ma", "mach", "马赫"):
        a = standard_atmosphere(altitude_m)["sound_speed_ms"]
        return value * a
    return value


def _alt_to_m(value: float, unit: str) -> float:
    u = (unit or "m").strip().lower()
    if u in ("km", "千米", "公里"):
        return value * 1000.0
    if u in ("ft", "feet", "英尺"):
        return value * 0.3048
    return value


def _len_to_m(value: float, unit: str) -> float:
    u = (unit or "m").strip().lower()
    if u in ("mm", "毫米"):
        return value / 1000.0
    if u in ("cm", "厘米"):
        return value / 100.0
    if u in ("ft", "feet", "英尺"):
        return value * 0.3048
    return value


def _mass_to_kg(value: float, unit: str) -> float:
    u = (unit or "kg").strip().lower()
    if u in ("g", "克"):
        return value / 1000.0
    if u in ("lb", "lbs", "磅"):
        return value * 0.45359237
    return value


def _area_to_m2(value: float, unit: str) -> float:
    u = (unit or "m2").strip().lower()
    if u in ("ft2", "ft²"):
        return value * 0.09290304
    return value


def _match(pattern: str, text: str, flags: int = re.IGNORECASE) -> re.Match | None:
    return re.search(pattern, text, flags)


def _is_negated(text: str, pos: int) -> bool:
    prefix = text[max(0, pos - 12):pos]
    return bool(_NEGATION_RE.search(prefix))


def _add(
    items: list[RequirementConstraint],
    cid: str,
    quantity: str,
    operator: str,
    value: float,
    unit: str,
    quote: str,
    unit_original: str = "",
    *,
    hard: bool = True,
    value_si_upper: float | None = None,
    source_kind: str = "explicit_user",
) -> None:
    if not math.isfinite(value):
        return
    # 若同 quantity 已存在，覆盖更新（优先更精确的显式解析）
    for idx, existing in enumerate(items):
        if existing.quantity == quantity:
            items[idx] = RequirementConstraint(
                id=cid, quantity=quantity, operator=operator,
                value_si=float(value), unit_si=unit, hard=hard,
                source_quote=quote.strip(),
                unit_original=unit_original or unit,
                value_si_upper=value_si_upper,
                source_kind=source_kind,
            )
            return
    items.append(RequirementConstraint(
        id=cid, quantity=quantity, operator=operator,
        value_si=float(value), unit_si=unit, hard=hard,
        source_quote=quote.strip(),
        unit_original=unit_original or unit,
        value_si_upper=value_si_upper,
        source_kind=source_kind,
    ))


def _parse_layout_and_engine(text: str) -> tuple[dict[str, Any], list[str]]:
    """带否定消解与多布局对比识别的布局/动力解析。"""
    lowered = text.lower()
    affirmed_cfgs: list[tuple[int, str, str]] = []
    excluded_cfgs: list[str] = []
    for cfg_name, keywords in _CONFIG_KEYWORDS:
        for kw in keywords:
            for m in re.finditer(re.escape(kw), lowered):
                if _is_negated(lowered, m.start()):
                    if cfg_name not in excluded_cfgs:
                        excluded_cfgs.append(cfg_name)
                else:
                    affirmed_cfgs.append((m.start(), cfg_name, kw))
                    break

    # 去重保持出现顺序
    seen_aff: list[str] = []
    for _, cname, _ in sorted(affirmed_cfgs, key=lambda x: x[0]):
        if cname not in excluded_cfgs and cname not in seen_aff:
            seen_aff.append(cname)

    # 是否存在多构型对比/权衡意图
    trade_layouts: list[str] = []
    has_compare = bool(re.search(r"比较|对比|权衡|哪[种个].*更[好优]|compare|trade[\s-]?study|versus|(?<![A-Za-z])vs\.?(?![A-Za-z])", lowered))
    if has_compare and len(seen_aff) >= 2:
        trade_layouts = list(seen_aff)

    # 选择主构型：排除被否定者后，优先非 conventional 专用构型（若非对比模式），否则取首个肯定构型
    chosen_cfg: str | None = None
    if seen_aff:
        if trade_layouts:
            chosen_cfg = seen_aff[0]
        else:
            non_conv = [c for c in seen_aff if c != "conventional"]
            chosen_cfg = non_conv[0] if non_conv else seen_aff[0]

    twin_vtail = False
    for kw in _TWIN_VTAIL_KEYWORDS:
        for m in re.finditer(re.escape(kw), lowered):
            if not _is_negated(lowered, m.start()):
                twin_vtail = True
                break
        if twin_vtail:
            break

    affirmed_engs: list[tuple[int, str]] = []
    excluded_engs: list[str] = []
    for eng_name, keywords in _ENGINE_KEYWORDS:
        for kw in keywords:
            for m in re.finditer(re.escape(kw), lowered):
                if _is_negated(lowered, m.start()):
                    if eng_name not in excluded_engs:
                        excluded_engs.append(eng_name)
                else:
                    affirmed_engs.append((m.start(), eng_name))
                    break
    chosen_eng: str | None = None
    # 排除被否定项，并按特异性（EJ115/TWP50/turboprop/turbojet/piston/hybrid/electric）优先
    valid_engs = [e for _, e in affirmed_engs if e not in excluded_engs]
    if valid_engs:
        priority = ("EJ115", "TWP50", "turboprop", "turbojet", "piston", "hybrid", "electric")
        for p in priority:
            if p in valid_engs:
                chosen_eng = p
                break

    prefs = {
        "configuration": chosen_cfg,
        "excluded_configurations": excluded_cfgs,
        "twin_vtail": twin_vtail,
        "engine": chosen_eng,
        "excluded_engines": excluded_engs,
    }
    return prefs, trade_layouts


def _detect_airfoil(text: str) -> tuple[str | None, str]:
    """识别显式翼型名称（NACA 4/5/6 系及非 NACA 经典/Profili 翼型）。"""
    for pat in _AIRFOIL_PATTERNS:
        m = re.search(pat, text, re.IGNORECASE)
        if not m:
            continue
        raw = m.group(1).strip()
        if raw.upper().startswith("NACA"):
            digits = re.sub(r"\D", "", raw)
            if 4 <= len(digits) <= 6:
                return "NACA" + digits, m.group(0)
        # 避免把纯数字速度/编号误判为翼型（如 E300 需附近或严格前缀）
        if re.fullmatch(r"E\d{3}", raw, re.IGNORECASE):
            window = text[max(0, m.start() - 12):min(len(text), m.end() + 12)]
            if not re.search(r"翼型|airfoil|eppler|foil", window, re.IGNORECASE):
                continue
        if re.fullmatch(r"S\d{4}(?:-\d+)?", raw, re.IGNORECASE):
            window = text[max(0, m.start() - 12):min(len(text), m.end() + 12)]
            if not re.search(r"翼型|airfoil|selig|foil", window, re.IGNORECASE):
                continue
        # 归一化 Clark Y 大小写
        if re.fullmatch(r"clark[\s-]*y", raw, re.IGNORECASE):
            return "Clark Y", m.group(0)
        return re.sub(r"\s+", " ", raw).upper() if raw.upper().startswith(("SD", "MH", "AG", "RG", "FX", "ZAGI", "EH", "GOE", "HQ")) else raw, m.group(0)

    # 回退：在“翼型/airfoil”关键词附近抓取候选名并用 airfoils 库验证
    m = re.search(
        r"(?:翼型|airfoil)[^A-Za-z0-9\u4e00-\u9fff]{0,6}(?:采用|选用|使用|为|用)?\s*([A-Za-z][A-Za-z0-9._ -]{2,24})",
        text, re.IGNORECASE,
    )
    if m:
        cand = m.group(1).strip().rstrip(".,;，。；")
        try:
            from .airfoils import find_airfoil
            found = find_airfoil(cand)
            if found is not None:
                return str(found["name"]), m.group(0)
        except Exception:
            pass
    return None, ""


def _parse_modification_ops(text: str) -> list[dict[str, Any]]:
    """解析自然语言相对增减修改操作（含常规/非规则布局百分比缩放与角度/尺寸绝对增减）。"""
    ops: list[dict[str, Any]] = []
    pct_patterns = (
        ("wing.aspect_ratio", r"(?:机翼|主翼)?展弦比|aspect\s*ratio|(?<![A-Za-z])ar(?![A-Za-z])"),
        ("wing.area_m2", r"(?:机翼面积|主翼面积|(?<![鸭尾平垂后小])翼面积|参考面积|wing\s*area)"),
        ("wing.span_m", r"(?:机翼|主翼)?翼展(?!弦比)|wingspan|wing\s*span"),
        ("htail.area_m2", r"(?:平尾|水平尾翼)(?:面积|容积|容量)?"),
        ("vtail.area_m2", r"(?:垂尾|垂直尾翼|V\s*尾)(?:面积|容积|容量)?"),
        ("fuselage.length_m", r"机身(?:长度|长)?|fuselage\s*length"),
        ("fuselage.diameter_m", r"机身(?:最大)?直径|fuselage\s*diameter"),
        ("canard.area_m2", r"(?:鸭翼|前鸭翼)(?:面积|比例|尺寸)?|canard(?:\s*area)?"),
        ("tandem_wing.area_m2", r"(?:串列)?后翼(?:面积|比例|尺寸)?|tandem\s*(?:rear|wing)"),
        ("winglet.scale", r"(?:翼梢)?小翼(?:面积|高度|尺寸|比例)?|winglet"),
    )
    inc_words = r"(?:增加|增大|加大|调大|加长|延长|增长|加宽|放大|提高|扩大|上调|increase\w*\s*(?:by)?)"
    dec_words = r"(?:减小|减少|缩短|缩小|调小|变小|降低|减短|下调|decrease\w*\s*(?:by)?|reduce\w*\s*(?:by)?)"
    for target, subj in pct_patterns:
        m_inc = re.search(rf"(?:{subj})[^0-9。；;，,\n]{{0,8}}{inc_words}\s*{_POS_NUM}\s*(?:%|％)", text, re.IGNORECASE)
        if m_inc:
            val = _num(m_inc.group(1))
            if val is not None and val > 0:
                ops.append({"target": target, "mode": "relative_pct", "delta": +val, "quote": m_inc.group(0).strip()})
                continue
        m_dec = re.search(rf"(?:{subj})[^0-9。；;，,\n]{{0,8}}{dec_words}\s*{_POS_NUM}\s*(?:%|％)", text, re.IGNORECASE)
        if m_dec:
            val = _num(m_dec.group(1))
            if val is not None and val > 0:
                ops.append({"target": target, "mode": "relative_pct", "delta": -val, "quote": m_dec.group(0).strip()})

    # 角度类相对增减操作（例如“鸭翼安装角增加 1 度”“V 尾上反角增大 5 度”“翼尖负扭转增加 2 度”）
    abs_deg_patterns = (
        ("canard.incidence_deg", r"鸭翼(?:相对主翼)?安装角(?:差)?|canard\s*incidence"),
        ("tandem_wing.decalage_deg", r"(?:前后翼|串列翼?)(?:相对)?安装角差|tandem\s*decalage"),
        ("vtail.dihedral_deg", r"(?:V\s*尾|v[- ]?tail)(?:上反角|倾角|dihedral)"),
        ("wing.twist_deg", r"(?:机翼|主翼|翼尖)(?:负)?扭转(?:角)?|washout|twist"),
        ("wing.incidence_deg", r"(?:机翼|主翼)安装角|wing\s*incidence"),
    )
    for target, subj in abs_deg_patterns:
        m_inc = re.search(
            rf"(?:{subj})[^0-9。；;，,\n]{{0,8}}{inc_words}\s*{_POS_NUM}\s*(?:°|度|deg)",
            text, re.IGNORECASE,
        )
        if m_inc:
            val = _num(m_inc.group(1))
            if val is not None and val > 0:
                signed = -val if (target == "wing.twist_deg" and ("负扭转" in m_inc.group(0) or "washout" in m_inc.group(0).lower())) else +val
                ops.append({"target": target, "mode": "delta_abs", "delta": signed, "unit": "deg", "quote": m_inc.group(0).strip()})
                continue
        m_dec = re.search(
            rf"(?:{subj})[^0-9。；;，,\n]{{0,8}}{dec_words}\s*{_POS_NUM}\s*(?:°|度|deg)",
            text, re.IGNORECASE,
        )
        if m_dec:
            val = _num(m_dec.group(1))
            if val is not None and val > 0:
                signed = +val if (target == "wing.twist_deg" and ("负扭转" in m_dec.group(0) or "washout" in m_dec.group(0).lower())) else -val
                ops.append({"target": target, "mode": "delta_abs", "delta": signed, "unit": "deg", "quote": m_dec.group(0).strip()})
    return ops


def _infer_objective_priority(text: str, mission_profile: dict[str, Any], engine: str | None) -> str:
    lowered = text.lower()
    if any(k in lowered for k in ("续航优先", "长航时", "最长续航", "航程优先", "endurance", "loiter", "太阳能", "solar")) or mission_profile.get("endurance_h") or mission_profile.get("range_km"):
        return "endurance"
    if any(k in lowered for k in ("短距起降", "stol", "起飞滑跑", "跑道", "低速")) or mission_profile.get("takeoff_distance_m"):
        return "stol"
    if any(k in lowered for k in ("高速", "靶机", "高速低阻", "突防", "高机动", "dash", "high speed", "high-speed")) or engine in ("EJ115", "turbojet"):
        return "speed"
    if any(k in lowered for k in ("大载荷", "货运", "cargo", "payload")):
        return "payload"
    return "balanced"


def parse_requirement_set(prompt: str) -> RequirementSet:
    text = (prompt or "").strip()
    result = RequirementSet(raw_text=text)
    if not text:
        result.missing_required_data = ["mtow", "altitude", "stall_speed_max", "payload_mass"]
        return result

    # 1) 布局、双垂尾、动力（带否定与多构型对比识别）
    prefs, trade_layouts = _parse_layout_and_engine(text)
    result.aircraft_preferences = prefs
    if trade_layouts:
        result.mission_profile["trade_study_layouts"] = trade_layouts
        result.intent_type = "trade_study"

    # 2) 相对修改操作（先提取，避免“展弦比增加 15%”被绝对值正则误匹配为 AR=15！）
    mod_ops = _parse_modification_ops(text)
    result.modification_ops = mod_ops
    if mod_ops or re.search(r"保持其他|其他保持|当前方案|当前设计|在此基础上|在现有案例基础上", text):
        if result.intent_type == "new_design":
            result.intent_type = "modify_design"
    rel_targets = {op["target"] for op in mod_ops}

    # 3) MTOW（中英双语；支持自然句式“设计一架 3 kg 微型飞翼无人机”，并严格排除载荷/电池/结构重量）
    mtow_val = None
    mtow_quote = ""
    mtow_unit = "kg"
    m_explicit_mtow = _match(
        r"(?:最大起飞重量|最大起飞质量|起飞重量|最大重量|全重|MTOW)[^0-9-，。；\n]{0,12}" + _POS_NUM + r"\s*" + _UNIT_MASS,
        text,
    )
    if m_explicit_mtow:
        v = _num(m_explicit_mtow.group(1))
        if v is not None and v > 0:
            mtow_val = _mass_to_kg(v, m_explicit_mtow.group(2))
            mtow_quote = m_explicit_mtow.group(0)
            mtow_unit = m_explicit_mtow.group(2)
    if mtow_val is None:
        _non_mtow_prefix = re.compile(
            r"(?:载荷|负载|电池|吊舱|挂载|携带|搭载|燃油|结构|机翼|机身|尾翼|动力|航电|有效|任务|payload|battery|fuel)[^0-9，。；,\n]{0,6}$",
            re.IGNORECASE,
        )
        _aircraft_suffix_pat = (
            _POS_NUM + r"\s*" + _UNIT_MASS
            + r"(?:[^0-9，。；,\n]{0,14}(?:级|无人机|飞机|靶机|飞行器|飞翼|鸭翼|串列翼|V\s*尾|布局|electric|turboprop|turbojet|fixed[- ]wing|uav|aircraft))"
        )
        for m in re.finditer(_aircraft_suffix_pat, text, re.IGNORECASE):
            prefix = text[max(0, m.start() - 12):m.start()]
            if _non_mtow_prefix.search(prefix):
                continue
            v = _num(m.group(1))
            if v is not None and v > 0:
                mtow_val = _mass_to_kg(v, m.group(2))
                mtow_quote = m.group(0)
                mtow_unit = m.group(2)
                break
    if mtow_val is not None:
        _add(result.constraints, "req-mtow", "mtow", "le", mtow_val, "kg", mtow_quote, mtow_unit)
    else:
        result.missing_required_data.append("mtow")

    # 4) 海拔高度（区分 巡航/工作海拔 vs 起飞海拔 vs 实用升限；0 m 为合法输入）
    cruise_alt_m: float | None = None
    # 实用升限
    m_ceil = _match(r"(?:实用升限|升限|service\s*ceiling|ceiling)[^0-9-]{0,10}" + _POS_NUM + r"\s*" + _UNIT_ALT, text)
    if m_ceil:
        v = _num(m_ceil.group(1))
        if v is not None:
            result.mission_profile["ceiling_m"] = _alt_to_m(v, m_ceil.group(2))
    # 起飞海拔
    if re.search(r"海平面起飞|海平面起降|sea[\s-]?level\s*takeoff", text, re.IGNORECASE):
        result.mission_profile["takeoff_altitude_m"] = 0.0
    else:
        m_to_alt = _match(r"(?:起飞|起降)(?:海拔|高度)[^0-9-]{0,10}" + _NUMBER + r"\s*" + _UNIT_ALT, text)
        if m_to_alt:
            v = _num(m_to_alt.group(1))
            if v is not None:
                result.mission_profile["takeoff_altitude_m"] = _alt_to_m(v, m_to_alt.group(2))

    # 主/巡航/工作海拔（支持负值、0 m、大小写 KM、英文 "1500 m altitude" / "altitude 1500 m"）
    # 排除构件尺寸高度（如“起落架高度 0.35 m”“机身高度 0.4 m”“小翼高度 0.3 m”“离地高度 0.3 m”）
    _non_alt_height_prefix = re.compile(
        r"(?:起落架|机身|小翼|翼梢|垂尾|平尾|尾翼|机翼|货舱|设备舱|机腹|离地|安装|剖面|截面|轮|支架)[^0-9，。；,\n]{0,4}$",
        re.IGNORECASE,
    )
    for pat in (
        r"(?:巡航|工作|飞行|任务|设计)?(?:海拔|高度)[^0-9-，。；,\n]{0,10}" + _NUMBER + r"\s*" + _UNIT_ALT,
        _NUMBER + r"\s*" + _UNIT_ALT + r"\s*(?:海拔|高度|altitude|alt(?![A-Za-z]))",
        r"(?:altitude|alt)\s*(?:of|:|=)?\s*" + _NUMBER + r"\s*" + _UNIT_ALT,
    ):
        for m in re.finditer(pat, text, re.IGNORECASE):
            matched_str = m.group(0)
            if "海拔" not in matched_str and "alt" not in matched_str.lower():
                prefix = text[max(0, m.start() - 10):m.start()]
                if _non_alt_height_prefix.search(prefix):
                    continue
            v = _num(m.group(1))
            if v is not None:
                cruise_alt_m = _alt_to_m(v, m.group(2))
                _add(result.constraints, "req-altitude", "altitude", "eq", cruise_alt_m, "m", matched_str, m.group(2))
                break
        if cruise_alt_m is not None:
            break
    if cruise_alt_m is None:
        if "takeoff_altitude_m" in result.mission_profile:
            cruise_alt_m = float(result.mission_profile["takeoff_altitude_m"])
            quote = "海平面" if abs(cruise_alt_m) < 1e-6 else f"起飞海拔 {cruise_alt_m:g} m"
            _add(result.constraints, "req-altitude", "altitude", "eq", cruise_alt_m, "m", quote, "m")
        else:
            result.missing_required_data.append("altitude")
    alt_for_mach = cruise_alt_m if cruise_alt_m is not None else 2000.0

    # 5) 速度范围、巡航速度、失速速度上限、最低任务速度、最大俯冲速度
    # 5a 速度范围
    m = _match(_POS_NUM + r"\s*" + _RANGE_SEP + r"\s*" + _POS_NUM + r"\s*" + _UNIT_SPEED, text)
    if m:
        lo = _num(m.group(1))
        hi = _num(m.group(2))
        unit = m.group(3)
        if lo is not None and hi is not None and lo > 0 and hi > lo:
            lo_si = _speed_to_ms(lo, unit, alt_for_mach)
            hi_si = _speed_to_ms(hi, unit, alt_for_mach)
            _add(result.constraints, "req-speed-min", "minimum_speed", "le", lo_si, "m/s", m.group(0), unit)
            _add(result.constraints, "req-speed-max", "maximum_speed", "ge", hi_si, "m/s", m.group(0), unit)

    # 5b 巡航速度（含中文/英文/Ma/kt/km/h）
    for pat in (
        r"巡航(?:速度)?[^0-9]{0,10}(?:提高到|调整为|改为|为|约)?\s*" + _POS_NUM + r"\s*" + _UNIT_SPEED,
        r"(?:cruis(?:e|ing)\s*(?:speed|at)?|v_?cruise)\s*(?:of|:|=|at)?\s*" + _POS_NUM + r"\s*" + _UNIT_SPEED,
    ):
        m = _match(pat, text)
        if m:
            v = _num(m.group(1))
            if v is not None and v > 0:
                u = m.group(2)
                if u.lower() in ("ma", "mach", "马赫"):
                    result.mission_profile["cruise_mach"] = v
                v_si = _speed_to_ms(v, u, alt_for_mach)
                _add(result.constraints, "req-cruise", "cruise_speed", "eq", v_si, "m/s", m.group(0), u)
                break

    # 5c 失速速度上限（修复：失速(?:速度)?，支持 "失速≤11 m/s" / "失速速度降低到 15 m/s 以下" / 英文 "stall speed <= 14 m/s"）
    for pat in (
        r"失速(?:速度)?[^0-9]{0,12}(?:不超过|不大于|低于|降低到|降至|小于等于|≤|<=|<|小于)?\s*" + _POS_NUM + r"\s*" + _UNIT_SPEED,
        r"(?:stall\s*speed|v_?stall)[^0-9]{0,10}(?:<=|≤|<|under|below|max)?\s*" + _POS_NUM + r"\s*" + _UNIT_SPEED,
    ):
        m = _match(pat, text)
        if m:
            v = _num(m.group(1))
            if v is not None and v > 0:
                v_si = _speed_to_ms(v, m.group(2), result.mission_profile.get("takeoff_altitude_m", alt_for_mach))
                _add(result.constraints, "req-stall", "stall_speed_max", "le", v_si, "m/s", m.group(0), m.group(2))
                break
    if result.get("stall_speed_max") is None:
        result.missing_required_data.append("stall_speed_max")

    # 5d 最低任务速度（与失速独立）
    m = _match(r"(?:最低任务速度|最小飞行速度|最低飞行速度|最小使用速度|min(?:imum)?\s*operating\s*speed)[^0-9]{0,10}" + _POS_NUM + r"\s*" + _UNIT_SPEED, text)
    if m:
        v = _num(m.group(1))
        if v is not None and v > 0:
            v_si = _speed_to_ms(v, m.group(2), alt_for_mach)
            _add(result.constraints, "req-min-op", "minimum_operating_speed", "ge", v_si, "m/s", m.group(0), m.group(2))

    # 5e 最大俯冲速度
    m_dive = _match(r"(?:最大俯冲速度|俯冲速度|v_?dive|never\s*exceed\s*speed|v_?ne)[^0-9]{0,10}" + _POS_NUM + r"\s*" + _UNIT_SPEED, text)
    if m_dive:
        v = _num(m_dive.group(1))
        if v is not None and v > 0:
            result.mission_profile["v_dive_ms"] = _speed_to_ms(v, m_dive.group(2), alt_for_mach)

    # 6) 载荷（含“携带 8 kg 光电吊舱”与英文 payload）
    for pat in (
        r"(?:有效载荷|任务载荷|载荷重量|大载荷|载荷|payload)[^0-9]{0,10}" + _POS_NUM + r"\s*" + _UNIT_MASS,
        r"(?:携带|搭载|挂载)[^0-9]{0,6}" + _POS_NUM + r"\s*" + _UNIT_MASS + r"\s*(?:光电|任务|侦察|有效|测绘)?(?:吊舱|载荷|设备|相机|雷达)",
    ):
        m = _match(pat, text)
        if m:
            v = _num(m.group(1))
            if v is not None and v > 0:
                _add(result.constraints, "req-payload", "payload_mass", "eq", _mass_to_kg(v, m.group(2)), "kg", m.group(0), m.group(2))
                break
    if result.get("payload_mass") is None:
        result.missing_required_data.append("payload_mass")

    # 7) 多阶段任务性能指标：续航、航程、爬升率、起飞滑跑、稳盘坡度、抗侧风
    m_end = _match(r"(?:续航|航时|留空|endurance|loiter)[^0-9]{0,10}" + _POS_NUM + r"\s*(小时|h|hr|hrs|hours?|分钟|min)(?![A-Za-z])", text)
    if m_end:
        v = _num(m_end.group(1))
        if v is not None and v > 0:
            u = m_end.group(2).lower()
            result.mission_profile["endurance_h"] = v / 60.0 if u in ("分钟", "min") else v

    m_rng = _match(r"(?:航程|飞行距离|range)[^0-9]{0,10}" + _POS_NUM + r"\s*(km|千米|公里|nm|海里|m|米)(?![A-Za-z/])", text)
    if m_rng:
        v = _num(m_rng.group(1))
        if v is not None and v > 0:
            u = m_rng.group(2).lower()
            if u in ("m", "米"):
                result.mission_profile["range_km"] = v / 1000.0
            elif u in ("nm", "海里"):
                result.mission_profile["range_km"] = v * 1.852
            else:
                result.mission_profile["range_km"] = v

    m_roc = _match(r"(?:爬升率|海平面爬升率|rate\s*of\s*climb|(?<![A-Za-z])roc(?![A-Za-z]))[^0-9]{0,12}(?:不小于|不低于|大于等于|≥|>=|>)?\s*" + _POS_NUM + r"\s*" + _UNIT_SPEED, text)
    if m_roc:
        v = _num(m_roc.group(1))
        if v is not None and v > 0:
            result.mission_profile["climb_rate_ms"] = _speed_to_ms(v, m_roc.group(2), 0.0)

    # 禁止跨标点误抓（如“滑跑起降，起落架高度 0.35 m”），并设置固定翼跑道滑跑物理下限 >= 5 m
    m_to = _match(
        r"(?:起飞滑跑距离|起飞滑跑长度|起飞距离|滑跑距离|跑道长度|起飞滑跑(?![起降方模])|takeoff\s*(?:distance|roll))"
        r"[^0-9，。；;,\n]{0,10}?(?:不超过|不大于|≤|<=|<)?\s*" + _POS_NUM + r"\s*" + _UNIT_LEN,
        text,
    )
    if m_to:
        v = _num(m_to.group(1))
        if v is not None and v > 0:
            dist_m = _len_to_m(v, m_to.group(2))
            if dist_m >= 5.0:
                result.mission_profile["takeoff_distance_m"] = dist_m

    m_bank = _match(r"(?:坡度稳盘|稳盘坡度|盘旋坡度|bank\s*angle)[^0-9]{0,8}" + _POS_NUM + r"\s*(?:°|度|deg)|" + _POS_NUM + r"\s*(?:°|度|deg)\s*(?:坡度稳盘|坡度盘旋|稳盘|bank)", text)
    if m_bank:
        v = _num(m_bank.group(1) or m_bank.group(2))
        if v is not None and 0 < v < 85:
            result.mission_profile["bank_angle_deg"] = v

    m_cw = _match(r"(?:抗侧风|抗|侧风|crosswind)[^0-9]{0,8}" + _POS_NUM + r"\s*" + _UNIT_SPEED + r"(?:\s*侧风)?", text)
    if m_cw and re.search(r"侧风|crosswind", m_cw.group(0), re.IGNORECASE):
        v = _num(m_cw.group(1))
        if v is not None and v > 0:
            result.mission_profile["crosswind_ms"] = _speed_to_ms(v, m_cw.group(2), 0.0)

    # 8) 几何约束：翼展、翼面积、展弦比（区间感知）、后掠角、上反角（与 V 尾隔离）、梢根比、静稳定、机身
    # 8a 翼展（非贪婪防吞掉“不超过”，支持前置“最大/上限/max”并排除“机翼展弦比”中的“翼展”子串）
    if "wing.span_m" not in rel_targets:
        for pat in (
            r"(?:最大|上限|max(?:imum)?\s*)?(?:翼展(?!弦比)|wingspan|wing\s*span)[^0-9，。；\n]{0,12}?(不超过|不大于|小于等于|≤|<=|<|小于|缩小到|减小到|调整为|改为|为)?\s*" + _POS_NUM + r"\s*" + _UNIT_LEN,
        ):
            m = _match(pat, text)
            if m:
                v = _num(m.group(2))
                if v is not None and v > 0:
                    quote = m.group(0)
                    op = "le" if re.search(r"最大|上限|max(?:imum)?|不超过|不大于|小于等于|≤|<=|<|小于", quote, re.IGNORECASE) else "eq"
                    _add(result.constraints, "req-span", "span_max", op, _len_to_m(v, m.group(3)), "m", quote, m.group(3))
                    break

    # 8b 机翼面积（排除鸭翼/尾翼/后翼面积）
    if "wing.area_m2" not in rel_targets:
        m = _match(r"(?:机翼面积|主翼面积|(?<![鸭尾平垂后小])翼面积|参考面积|wing\s*area)[^0-9，。；\n]{0,10}" + _POS_NUM + r"\s*" + _UNIT_AREA, text)
        if m:
            v = _num(m.group(1))
            if v is not None and v > 0:
                _add(result.constraints, "req-area", "wing_area", "eq", _area_to_m2(v, m.group(2)), "m2", m.group(0), m.group(2))

    # 8c 展弦比（非贪婪防吞运算符，排除相对增减%，完整保留区间 [lo, hi]）
    if "wing.aspect_ratio" not in rel_targets:
        m = _match(
            r"(?:展弦比|aspect\s*ratio|(?<![A-Za-z])AR(?![A-Za-z]))[^0-9，。；\n]{0,10}?(≥|>=|>|不小于|至少|≤|<=|<|不超过)?\s*"
            + _POS_NUM + r"(?:\s*" + _RANGE_SEP + r"\s*" + _POS_NUM + r")?(?!\s*(?:%|％))",
            text,
        )
        if m:
            lo = _num(m.group(2))
            hi = _num(m.group(3)) if m.group(3) else None
            if lo is not None and lo > 0:
                quote = m.group(0)
                if hi is not None and hi > lo:
                    _add(result.constraints, "req-ar", "aspect_ratio", "between", lo, "1", quote, value_si_upper=hi)
                    result.geometry_extra["aspect_ratio_max"] = hi
                elif re.search(r"≥|>=|>|不小于|至少", quote):
                    _add(result.constraints, "req-ar", "aspect_ratio", "ge", lo, "1", quote)
                elif re.search(r"≤|<=|<|不超过", quote):
                    _add(result.constraints, "req-ar", "aspect_ratio", "le", lo, "1", quote)
                else:
                    _add(result.constraints, "req-ar", "aspect_ratio", "eq", lo, "1", quote)

    # 8d 后掠角（支持负值与范围如 10~20 度）
    m_sw = _match(
        r"(?:机翼|前缘|四分之一弦)?后掠角[^0-9-]{0,10}(?:设为|改为|调整为|为)?\s*"
        + _NUMBER + r"(?:\s*" + _RANGE_SEP + r"\s*" + _NUMBER + r")?\s*(?:°|度|deg)",
        text,
    )
    if m_sw:
        lo = _num(m_sw.group(1))
        hi = _num(m_sw.group(2)) if m_sw.group(2) else None
        if lo is not None:
            if hi is not None and hi > lo:
                mid = 0.5 * (lo + hi)
                _add(result.constraints, "req-sweep", "wing_sweep", "between", mid, "deg", m_sw.group(0), value_si_upper=hi)
                result.geometry_extra["sweep_range_deg"] = [lo, hi]
            else:
                _add(result.constraints, "req-sweep", "wing_sweep", "eq", lo, "deg", m_sw.group(0))

    # 8e V 尾上反角（含倒 V 尾负角）vs 主翼上反角（严格分域隔离，杜绝 V 尾 45° 污染主翼）
    is_inverted_vtail = bool(re.search(r"倒\s*V\s*尾|inverted\s*v[- ]?tail", text, re.IGNORECASE))
    if "vtail.dihedral_deg" not in rel_targets:
        m_vt_dih = _match(
            r"(?:V\s*尾|v[- ]?tail)[^0-9-，。；\n]{0,10}(?:上反角|下反角|倾角|dihedral)[^0-9-，。；\n]{0,8}"
            + _NUMBER + r"\s*(?:°|度|deg)",
            text,
        )
        if m_vt_dih:
            v = _num(m_vt_dih.group(1))
            if v is not None and 15.0 <= abs(v) <= 70.0:
                if (is_inverted_vtail or "下反" in m_vt_dih.group(0)) and v > 0:
                    v = -v
                result.geometry_extra["tail_dihedral_deg"] = v
        elif is_inverted_vtail:
            result.geometry_extra["tail_dihedral_deg"] = -35.0

    for m_dih in re.finditer(
        r"(?:机翼|主翼)?(?:上反角|dihedral)[^0-9-]{0,10}(?:改为|设为|调整为|为)?\s*" + _NUMBER + r"\s*(?:°|度|deg)",
        text, re.IGNORECASE,
    ):
        prefix = text[max(0, m_dih.start() - 10):m_dih.start()]
        if re.search(r"(?:[Vv]\s*尾|v[- ]?tail|尾翼)\s*$", prefix, re.IGNORECASE):
            continue
        v = _num(m_dih.group(1))
        if v is not None:
            _add(result.constraints, "req-dihedral", "wing_dihedral", "eq", v, "deg", m_dih.group(0))
            break

    # 8e-2 非规则布局专属几何参数（翼梢小翼开关、飞翼扭转、主翼/鸭翼/串列翼安装角、中央垂尾、尾容）
    lowered_text = text.lower()
    m_wl = re.search(r"翼梢小翼|端板小翼|(?<![飞鸭])小翼|winglet", lowered_text)
    if m_wl:
        result.geometry_extra["winglet_enabled"] = not _is_negated(lowered_text, m_wl.start())
    m_fw_fin = re.search(r"中央垂尾|中心垂尾|背鳍|center\s*fin|vertical\s*fin", lowered_text)
    if m_fw_fin and not _is_negated(lowered_text, m_fw_fin.start()):
        result.geometry_extra["flying_wing_vertical_tail"] = True
    m_fuse_body = re.search(
        r"翼身融合机身|带(?:流线型)?中央(?:机身|体)|带独立机身|有中央机身|blended\s*(?:fuselage|pod)",
        lowered_text,
    )
    if m_fuse_body and not _is_negated(lowered_text, m_fuse_body.start()):
        result.geometry_extra["fuselage_style"] = "circular_profile"

    if "wing.twist_deg" not in rel_targets:
        m_tw = _match(
            r"(?:翼尖|机翼|主翼)?(负)?扭转(?:角)?[^0-9-，。；\n]{0,8}(?:设为|改为|调整为|为)?\s*"
            + _NUMBER + r"\s*(?:°|度|deg)",
            text,
        )
        if m_tw:
            v = _num(m_tw.group(2))
            if v is not None and -12.0 <= v <= 6.0:
                if m_tw.group(1) and v > 0:
                    v = -v
                result.geometry_extra["twist_deg"] = v

    if "wing.incidence_deg" not in rel_targets:
        m_wi = _match(
            r"(?:机翼|主翼|翼根)安装角[^0-9-，。；\n]{0,8}(?:设为|改为|调整为|为)?\s*"
            + _NUMBER + r"\s*(?:°|度|deg)",
            text,
        )
        if m_wi:
            v = _num(m_wi.group(1))
            if v is not None and -5.0 <= v <= 10.0:
                result.geometry_extra["wing_incidence_deg"] = v

    if "canard.incidence_deg" not in rel_targets:
        m_ci = _match(
            r"鸭翼(?:相对主翼)?安装角(?:差)?[^0-9-，。；\n]{0,8}(?:设为|改为|调整为|为)?\s*"
            + _NUMBER + r"\s*(?:°|度|deg)",
            text,
        )
        if m_ci:
            v = _num(m_ci.group(1))
            if v is not None and -4.0 <= v <= 10.0:
                result.geometry_extra["canard_incidence_deg"] = v

    if "tandem_wing.decalage_deg" not in rel_targets:
        m_td = _match(
            r"(?:前后翼|串列翼?)(?:相对)?安装角(?:差)?[^0-9-，。；\n]{0,8}(?:设为|改为|调整为|为)?\s*"
            + _NUMBER + r"\s*(?:°|度|deg)",
            text,
        )
        if m_td:
            v = _num(m_td.group(1))
            if v is not None and -2.0 <= v <= 8.0:
                result.geometry_extra["tandem_decalage_deg"] = v

    m_vh = _match(r"(?:平尾(?:尾容|容量|容积)|(?<![A-Za-z])Vh(?![A-Za-z]))[^0-9，。；\n]{0,6}(?:为|设为|取)?\s*" + _POS_NUM, text)
    if m_vh:
        v = _num(m_vh.group(1))
        if v is not None and 0.15 <= v <= 1.50:
            result.geometry_extra["tail_volume_h"] = v
    m_vv = _match(r"(?:垂尾(?:尾容|容量|容积)|(?<![A-Za-z])Vv(?![A-Za-z]))[^0-9，。；\n]{0,6}(?:为|设为|取)?\s*" + _POS_NUM, text)
    if m_vv:
        v = _num(m_vv.group(1))
        if v is not None and 0.01 <= v <= 0.15:
            result.geometry_extra["tail_volume_v"] = v

    # 8f 梢根比
    m_taper = _match(r"(?:机翼)?(?:梢根比|根梢比|taper\s*ratio)[^0-9]{0,10}(?:改为|设为|调整为|为)?\s*" + _POS_NUM, text)
    if m_taper:
        v = _num(m_taper.group(1))
        if v is not None and 0.1 <= v <= 1.0:
            result.geometry_extra["taper_ratio"] = v

    # 8g 静稳定裕度（支持百分数 10% 与小数 0.08）
    m_sm = _match(r"(?:纵向)?(?:静稳定裕度|静稳定|稳定裕度|static\s*margin|(?<![A-Za-z])sm(?![A-Za-z]))[^0-9]{0,10}(?:取|为|设为|改为)?\s*" + _POS_NUM + r"\s*(%|％)?", text)
    if m_sm:
        v = _num(m_sm.group(1))
        if v is not None and v >= 0:
            has_pct = bool(m_sm.group(2))
            sm_val = v / 100.0 if (has_pct or v > 1.0) else v
            if 0.0 <= sm_val <= 0.50:
                result.geometry_extra["static_margin"] = sm_val

    # 8h 机身长度与直径（含相对缩短/加长）
    if "fuselage.length_m" not in rel_targets:
        m_fl = _match(r"机身(?:长度|长)[^0-9]{0,10}(?:改为|调整为|增加到|加长到|缩短到|为)?\s*" + _POS_NUM + r"\s*" + _UNIT_LEN, text)
        if m_fl:
            v = _num(m_fl.group(1))
            if v is not None and v > 0:
                result.geometry_extra["fuselage_length_m"] = _len_to_m(v, m_fl.group(2))
    else:
        for op in mod_ops:
            if op["target"] == "fuselage.length_m":
                result.geometry_extra["fuselage_length_scale"] = max(0.4, 1.0 + op["delta"] / 100.0)
                break

    if "fuselage.diameter_m" not in rel_targets:
        m_fd = _match(r"机身(?:最大)?直径[^0-9]{0,10}(?:改为|调整为|减小到|增大到|为)?\s*" + _POS_NUM + r"\s*" + _UNIT_LEN, text)
        if m_fd:
            v = _num(m_fd.group(1))
            if v is not None and v > 0:
                result.geometry_extra["fuselage_diameter_m"] = _len_to_m(v, m_fd.group(2))

    # 9) 显式翼型识别与锁定（先分离“鸭翼翼型”，再识别主翼翼型，避免鸭翼翼型误锁主翼）
    text_for_main_af = text
    m_can_af = re.search(
        r"(?:鸭翼|前鸭翼)翼型[^A-Za-z0-9\u4e00-\u9fff]{0,4}(?:采用|选用|使用|为|用)?\s*([^，。；,\n]{2,26})",
        text, re.IGNORECASE,
    )
    if m_can_af:
        can_af, _ = _detect_airfoil(m_can_af.group(1))
        if can_af:
            result.geometry_extra["canard_airfoil"] = can_af
            text_for_main_af = text[:m_can_af.start()] + " " + text[m_can_af.end():]
    airfoil_name, airfoil_quote = _detect_airfoil(text_for_main_af)
    if airfoil_name:
        result.constraints.append(RequirementConstraint(
            id="req-airfoil", quantity="airfoil", operator="eq",
            value_si=0.0, unit_si="name", source_quote=airfoil_quote,
            confirmed=True,
        ))
        result.explicit_airfoil = airfoil_name
        result.assumptions.append(f"显式翼型 {airfoil_name} 已锁定")

    # 10) 任务目标优先级
    result.mission_profile["objective_priority"] = _infer_objective_priority(
        text, result.mission_profile, prefs.get("engine")
    )

    # 11) 区间感知几何与工况一致性检查
    _run_consistency_checks(result)
    return result


def _run_consistency_checks(result: RequirementSet) -> None:
    """检查几何恒等式（区间感知）与速度包线一致性，生成冲突与澄清问题。"""
    result.conflicts = []
    result.clarification_questions = []

    span = result.get("span_max")
    area = result.get("wing_area")
    ar = result.get("aspect_ratio")
    if span and area and ar:
        ar_low = 0.0 if ar.operator == "le" else ar.value_si
        ar_high = (ar.value_si_upper if ar.value_si_upper is not None
                   else (float("inf") if ar.operator == "ge" else ar.value_si))
        implied_at_span = span.value_si ** 2 / max(area.value_si, 1e-12)
        if span.operator == "le":
            # 翼展为上限 b <= b_max：仅当存在展弦比下界（ar_low > 0）且 sqrt(S*ar_low) > b_max 时才冲突
            req_span_min = math.sqrt(max(area.value_si * ar_low, 0.0))
            if ar_low > 0.0 and req_span_min > span.value_si * 1.02:
                result.conflicts.append({
                    "quantity": "span_area_ar",
                    "message": "翼展上限、机翼面积与展弦比下限不相容",
                    "span_m": span.value_si,
                    "area_m2": area.value_si,
                    "implied_ar": round(implied_at_span, 4),
                    "stated_ar": ar_low,
                    "required_span_m": round(req_span_min, 3),
                })
                result.clarification_questions.append(
                    f"面积 {area.value_si:.2f} m² 与展弦比 {ar_low:g} 至少需要翼展 {req_span_min:.2f} m，"
                    f"超出上限 {span.value_si:.2f} m；请确认放宽翼展上限还是降低面积/展弦比。"
                )
        else:
            # 翼展为精确值 b = span：implied_ar 必须落入 [ar_low, ar_high] ±2%
            if implied_at_span < ar_low * 0.98 or implied_at_span > ar_high * 1.02:
                result.conflicts.append({
                    "quantity": "span_area_ar",
                    "message": "翼展、面积与展弦比不一致",
                    "span_m": span.value_si,
                    "area_m2": area.value_si,
                    "implied_ar": round(implied_at_span, 4),
                    "stated_ar": ar_low,
                })
                result.clarification_questions.append(
                    f"显式翼展 {span.value_si:g} m 与面积 {area.value_si:g} m² 对应展弦比 {implied_at_span:.2f}，"
                    f"与声明值 {ar_low:g} 不一致，请确认以哪两项为准。"
                )

    # 速度包线一致性
    stall = result.get("stall_speed_max")
    cruise = result.get("cruise_speed")
    vmin = result.get("minimum_speed")
    vmax = result.get("maximum_speed")
    if stall and cruise and stall.value_si >= cruise.value_si:
        result.conflicts.append({
            "quantity": "speed_envelope",
            "message": "失速速度上限大于或等于巡航速度",
            "stall_speed_max_ms": stall.value_si,
            "cruise_speed_ms": cruise.value_si,
        })
        result.clarification_questions.append(
            f"失速上限 ({stall.value_si:.1f} m/s) >= 巡航速度 ({cruise.value_si:.1f} m/s)，请核对速度单位与数值。"
        )
    if vmin and vmax and vmin.value_si >= vmax.value_si:
        result.conflicts.append({
            "quantity": "speed_range",
            "message": "最小速度大于或等于最大速度",
            "speed_min_ms": vmin.value_si,
            "speed_max_ms": vmax.value_si,
        })

    # 载荷与 MTOW 一致性
    mtow = result.get("mtow")
    payload = result.get("payload_mass")
    if mtow and payload and payload.value_si >= mtow.value_si * 0.65:
        result.conflicts.append({
            "quantity": "payload_fraction",
            "message": "任务载荷占比超过 65% MTOW，常规固定翼难以满足结构与能源闭合",
            "payload_kg": payload.value_si,
            "mtow_kg": mtow.value_si,
        })
        result.clarification_questions.append(
            f"载荷 {payload.value_si:.1f} kg 占 MTOW {mtow.value_si:.1f} kg 比例过高，请确认 MTOW 或载荷质量。"
        )


# --------------------------------------------------------------------------- #
# Phase-0 LLM 结构化抽取提示与确定性合并
# --------------------------------------------------------------------------- #
PHASE0_SYSTEM_PROMPT = """你是航空概念设计需求解析器。只输出一个合法 JSON 对象（不要输出 Markdown 代码块或额外文字），从用户自然语言与附件技术数据中抽取结构化飞行工况与设计意图。
规则：
1. 仅填写文本明确给出的字段，未提及的字段填 null，禁止编造数值！
2. 必须把单位统一为 SI（kg、m、m/s、m2、deg、h、km）；马赫数按该高度声速换算或填 cruise_mach。
3. 严禁混淆 V 尾上反角（tail_dihedral_deg）与主翼上反角（wing_dihedral_deg）。
4. 遇到否定句式（如“不要飞翼”“非电动”）填入 excluded_configurations / excluded_engines，不要误填为主构型。
5. 相对修改（如“展弦比增加 15%”“机身缩短 10%”）填入 modification_ops，不要填成绝对数值。
输出 JSON 结构：
{
  "intent_type": "new_design|modify_design|trade_study",
  "configuration": "conventional|vtail|flying_wing|canard|tandem|null",
  "excluded_configurations": [],
  "twin_vtail": false,
  "engine": "electric|EJ115|TWP50|turboprop|turbojet|piston|hybrid|null",
  "mtow_kg": null, "payload_kg": null, "altitude_m": null,
  "takeoff_altitude_m": null, "ceiling_m": null, "climb_rate_ms": null,
  "takeoff_distance_m": null, "endurance_h": null, "range_km": null,
  "bank_angle_deg": null, "crosswind_ms": null, "v_dive_ms": null,
  "speed_min_ms": null, "speed_cruise_ms": null, "speed_max_ms": null,
  "cruise_mach": null, "stall_speed_max_ms": null, "min_operating_speed_ms": null,
  "span_max_m": null, "wing_area_m2": null, "aspect_ratio": null, "aspect_ratio_max": null,
  "taper_ratio": null, "wing_sweep_deg": null, "wing_dihedral_deg": null,
  "twist_deg": null, "wing_incidence_deg": null, "winglet_enabled": null, "winglet_scale": null,
  "canard_incidence_deg": null, "canard_area_scale": null, "canard_airfoil": null,
  "tandem_decalage_deg": null, "tandem_rear_scale": null, "flying_wing_vertical_tail": null,
  "tail_dihedral_deg": null, "tail_volume_h": null, "tail_volume_v": null, "static_margin": null,
  "fuselage_length_m": null, "fuselage_diameter_m": null,
  "explicit_airfoil": null,
  "trade_study_layouts": [],
  "objective_priority": "endurance|speed|stol|payload|balanced|null",
  "modification_ops": [{"target": "wing.aspect_ratio", "mode": "relative_pct", "delta": 15.0}]
}"""


def merge_llm_mission_extraction(reqset: RequirementSet, extracted: dict[str, Any]) -> RequirementSet:
    """将 Phase-0 LLM 结构化抽取结果经确定性物理边界校验后合并入 RequirementSet。

    合并原则：
    - 规则解析未提取到的字段，由校验通过的 LLM 抽取补齐（标记 source_kind='llm_extracted'）；
    - 对否定布局/多构型对比/复杂任务剖面，LLM 抽取可覆盖不确定的默认判断；
    - 严禁非法值（NaN/负数重量/越界比例）进入契约；最终重跑一致性冲突检查。
    """
    if not isinstance(extracted, dict):
        return reqset

    alt_m = reqset.get("altitude").value_si if reqset.get("altitude") else None
    llm_alt = _num(extracted.get("altitude_m"))
    if alt_m is None and llm_alt is not None and -500.0 <= llm_alt <= 25000.0:
        _add(reqset.constraints, "req-altitude", "altitude", "eq", llm_alt, "m", "LLM 抽取", source_kind="llm_extracted")
        alt_m = llm_alt
        if "altitude" in reqset.missing_required_data:
            reqset.missing_required_data.remove("altitude")
    alt_for_mach = alt_m if alt_m is not None else 2000.0

    # 数值约束补齐表：(json_key, cid, quantity, op, unit, lo, hi, missing_key)
    numeric_map = (
        ("mtow_kg", "req-mtow", "mtow", "le", "kg", 0.1, 50000.0, "mtow"),
        ("payload_kg", "req-payload", "payload_mass", "eq", "kg", 0.01, 20000.0, "payload_mass"),
        ("speed_min_ms", "req-speed-min", "minimum_speed", "le", "m/s", 2.0, 350.0, None),
        ("speed_cruise_ms", "req-cruise", "cruise_speed", "eq", "m/s", 3.0, 400.0, None),
        ("speed_max_ms", "req-speed-max", "maximum_speed", "ge", "m/s", 5.0, 500.0, None),
        ("stall_speed_max_ms", "req-stall", "stall_speed_max", "le", "m/s", 2.0, 120.0, "stall_speed_max"),
        ("min_operating_speed_ms", "req-min-op", "minimum_operating_speed", "ge", "m/s", 2.0, 200.0, None),
        ("span_max_m", "req-span", "span_max", "le", "m", 0.2, 80.0, None),
        ("wing_area_m2", "req-area", "wing_area", "eq", "m2", 0.02, 500.0, None),
        ("aspect_ratio", "req-ar", "aspect_ratio", "eq", "1", 2.0, 40.0, None),
        ("wing_sweep_deg", "req-sweep", "wing_sweep", "eq", "deg", -35.0, 60.0, None),
        ("wing_dihedral_deg", "req-dihedral", "wing_dihedral", "eq", "deg", -15.0, 15.0, None),
    )
    for jkey, cid, qty, op, unit, lo, hi, mkey in numeric_map:
        if reqset.get(qty) is not None:
            continue
        val = _num(extracted.get(jkey))
        if val is not None and lo <= val <= hi:
            upper = None
            if qty == "aspect_ratio":
                hi_ar = _num(extracted.get("aspect_ratio_max"))
                if hi_ar is not None and hi_ar > val and hi_ar <= 40.0:
                    op = "between"
                    upper = hi_ar
                    reqset.geometry_extra["aspect_ratio_max"] = hi_ar
            _add(reqset.constraints, cid, qty, op, val, unit, "LLM 抽取",
                 value_si_upper=upper, source_kind="llm_extracted")
            if mkey and mkey in reqset.missing_required_data:
                reqset.missing_required_data.remove(mkey)

    # 若给出 cruise_mach 且缺 cruise_speed，换算为 m/s
    mach = _num(extracted.get("cruise_mach"))
    if mach is not None and 0.02 <= mach <= 0.95:
        reqset.mission_profile.setdefault("cruise_mach", mach)
        if reqset.get("cruise_speed") is None:
            vc = _speed_to_ms(mach, "Ma", alt_for_mach)
            _add(reqset.constraints, "req-cruise", "cruise_speed", "eq", vc, "m/s", f"Ma {mach}", "Ma", source_kind="llm_extracted")

    # 构型与动力补齐
    valid_cfgs = {"conventional", "vtail", "flying_wing", "canard", "tandem"}
    llm_cfg = str(extracted.get("configuration") or "").strip().lower()
    if llm_cfg in valid_cfgs and not reqset.aircraft_preferences.get("configuration"):
        reqset.aircraft_preferences["configuration"] = llm_cfg
    llm_excl = [str(c).strip().lower() for c in (extracted.get("excluded_configurations") or []) if str(c).strip().lower() in valid_cfgs]
    if llm_excl:
        merged_excl = list(dict.fromkeys(list(reqset.aircraft_preferences.get("excluded_configurations") or []) + llm_excl))
        reqset.aircraft_preferences["excluded_configurations"] = merged_excl
    if extracted.get("twin_vtail") is True:
        reqset.aircraft_preferences["twin_vtail"] = True

    valid_engs = {
        "electric": "electric",
        "ej115": "EJ115",
        "twp50": "TWP50",
        "turboprop": "turboprop",
        "turbojet": "turbojet",
        "piston": "piston",
        "hybrid": "hybrid",
    }
    llm_eng_key = str(extracted.get("engine") or "").strip().lower()
    if llm_eng_key in valid_engs and not reqset.aircraft_preferences.get("engine"):
        reqset.aircraft_preferences["engine"] = valid_engs[llm_eng_key]

    # 任务剖面扩展字段
    mission_bounds = {
        "takeoff_altitude_m": (-500.0, 6000.0),
        "ceiling_m": (100.0, 25000.0),
        "climb_rate_ms": (0.2, 60.0),
        "takeoff_distance_m": (5.0, 3000.0),
        "endurance_h": (0.05, 100.0),
        "range_km": (1.0, 20000.0),
        "bank_angle_deg": (5.0, 80.0),
        "crosswind_ms": (1.0, 40.0),
        "v_dive_ms": (10.0, 400.0),
    }
    # 兼容 LLM 返回扁平字段或嵌套 mission_profile / geometry_extra 两种格式
    mp_nested = extracted.get("mission_profile") if isinstance(extracted.get("mission_profile"), dict) else {}
    gx_nested = extracted.get("geometry_extra") if isinstance(extracted.get("geometry_extra"), dict) else {}
    for key, (lo, hi) in mission_bounds.items():
        if key not in reqset.mission_profile:
            raw_v = extracted.get(key) if extracted.get(key) is not None else mp_nested.get(key)
            v = _num(raw_v)
            if v is not None and lo <= v <= hi:
                reqset.mission_profile[key] = v

    if not reqset.mission_profile.get("trade_study_layouts"):
        raw_tl = extracted.get("trade_study_layouts") or mp_nested.get("trade_study_layouts") or []
        tlayouts = [str(c).strip().lower() for c in raw_tl if str(c).strip().lower() in valid_cfgs]
        if len(tlayouts) >= 2:
            reqset.mission_profile["trade_study_layouts"] = tlayouts
            reqset.intent_type = "trade_study"

    llm_prio = str(extracted.get("objective_priority") or mp_nested.get("objective_priority") or "").strip().lower()
    if llm_prio in ("endurance", "speed", "stol", "payload", "balanced"):
        if reqset.mission_profile.get("objective_priority", "balanced") == "balanced":
            reqset.mission_profile["objective_priority"] = llm_prio

    # 几何附加字段（含非规则布局全参数与倒 V 尾负角）
    geom_bounds = {
        "taper_ratio": (0.1, 1.0),
        "tail_dihedral_deg": (-70.0, 70.0),
        "static_margin": (0.0, 0.5),
        "fuselage_length_m": (0.2, 30.0),
        "fuselage_diameter_m": (0.03, 5.0),
        "twist_deg": (-12.0, 6.0),
        "wing_incidence_deg": (-5.0, 10.0),
        "winglet_scale": (0.4, 2.5),
        "canard_incidence_deg": (-4.0, 10.0),
        "canard_area_scale": (0.4, 2.0),
        "tandem_decalage_deg": (-2.0, 8.0),
        "tandem_rear_scale": (0.5, 1.5),
        "tail_volume_h": (0.15, 1.5),
        "tail_volume_v": (0.01, 0.15),
    }
    for key, (lo, hi) in geom_bounds.items():
        if key not in reqset.geometry_extra:
            raw_v = extracted.get(key) if extracted.get(key) is not None else gx_nested.get(key)
            v = _num(raw_v)
            if v is not None and lo <= v <= hi:
                if key == "tail_dihedral_deg" and abs(v) < 15.0:
                    continue
                reqset.geometry_extra[key] = v
    for bkey in ("winglet_enabled", "flying_wing_vertical_tail"):
        if bkey not in reqset.geometry_extra:
            raw_b = extracted.get(bkey) if extracted.get(bkey) is not None else gx_nested.get(bkey)
            if isinstance(raw_b, bool):
                reqset.geometry_extra[bkey] = raw_b
    if "canard_airfoil" not in reqset.geometry_extra:
        caf = str(extracted.get("canard_airfoil") or gx_nested.get("canard_airfoil") or "").strip()
        if caf and caf.lower() not in ("null", "none", "auto"):
            reqset.geometry_extra["canard_airfoil"] = caf
    if "fuselage_style" not in reqset.geometry_extra:
        fstyle = str(extracted.get("fuselage_style") or gx_nested.get("fuselage_style") or "").strip().lower()
        if fstyle in ("circular_profile", "blended_pod", "pod"):
            reqset.geometry_extra["fuselage_style"] = "circular_profile"

    if not reqset.explicit_airfoil:
        af = str(extracted.get("explicit_airfoil") or "").strip()
        if af and af.lower() not in ("null", "none", "auto"):
            reqset.explicit_airfoil = af
            reqset.assumptions.append(f"LLM 识别显式翼型 {af} 已锁定")

    _valid_mod_targets = {
        "wing.aspect_ratio", "wing.area_m2", "wing.span_m", "wing.sweep_deg",
        "wing.dihedral_deg", "wing.taper_ratio", "wing.twist_deg",
        "fuselage.length_m", "fuselage.max_diameter_m",
        "tail.volume_h", "tail.volume_v", "tail.dihedral_deg",
        "canard.area_m2", "canard.incidence_deg",
        "tandem_wing.area_m2", "tandem_wing.decalage_deg",
        "winglet.scale", "spec.static_margin",
    }
    _valid_mod_modes = {"relative_pct", "absolute_delta", "set"}
    if not reqset.modification_ops and isinstance(extracted.get("modification_ops"), list):
        for op in extracted["modification_ops"]:
            if not isinstance(op, dict):
                continue
            target = str(op.get("target") or "").strip()
            mode = str(op.get("mode") or "relative_pct").strip()
            delta = _num(op.get("delta"))
            if (
                target in _valid_mod_targets
                and mode in _valid_mod_modes
                and delta is not None
                and math.isfinite(delta)
            ):
                reqset.modification_ops.append({
                    "target": target,
                    "mode": mode,
                    "delta": float(delta),
                    "quote": str(op.get("quote") or "LLM 抽取"),
                })

    _run_consistency_checks(reqset)
    return reqset


__all__ = [
    "SCHEMA_VERSION",
    "RequirementConstraint",
    "RequirementSet",
    "PHASE0_SYSTEM_PROMPT",
    "parse_requirement_set",
    "merge_llm_mission_extraction",
]
