"""统一神经符号自然语言工况解析引擎（Constraint IR，供螺旋桨 & 飞行器 AI 共享）。

设计原则
--------
1. **符号确定性底座**：全量工程 SI 单位换算（cm/mm/in/ft、km/h/kt/Ma、km/海平面、
   kgf/g/斤/lb、kW/hp）、分句否定作用域隔离、不等式约束识别（<= / >= / 区间 / 极值目标）、
   航模简写（``15x5.5``）、电调动力链推算（``6S 380KV``）、多旋翼单桨推力折算、多方案对比识别；
2. **结构化 Constraint IR**：每个字段携带 ``{value, min, max, op, source, unit_raw, evidence, confidence}``，
   明确区分用户显式给定（``explicit``）、物理推导（``derived``）、LLM 语义补全（``llm``）与默认假设（``assumed``）；
3. **LLM 混合语义增强（可选）**：接入 ``providers.chat(..., response_format={"type":"json_object"})``，
   用于处理口语化、复杂任务语境与多轮增量指令，并由确定性物理校验层核验防幻觉；
4. **物理冲突与澄清问题检测**：提前识别矛盾约束（如 5 寸桨配 500 N 推力、超音速叶尖、失速速度>巡航速度）。
"""
from __future__ import annotations

import json
import math
import re
from typing import Any

from . import air, airfoils
from .models import ShapeOptions
aircraft_airfoils = None

G0 = 9.80665

# ===================================================================== 基础正则与单位换算
_NUM = r"([0-9]+(?:\.[0-9]+)?)"
_NUM_SIGNED = r"([-+]?[0-9]+(?:\.[0-9]+)?)"
_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!？?\n]+")

_UPPER_MARKERS = (
    "不超过", "不要超过", "不高于", "不要高于", "不大于", "不要大于", "最多", "至多", "上限", "以内", "以下",
    "小于等于", "小于", "<=", "≤", "<", "max", "at most", "under", "below",
)
_LOWER_MARKERS = (
    "不低于", "不要低于", "不小于", "不要小于", "不少于", "不要少于", "至少", "最少", "下限", "以上",
    "大于等于", "大于", ">=", "≥", ">", "min", "at least", "above", "over",
)
_NEG_PREFIX_RE = re.compile(
    r"(?:不要用?|不用|别用|无需|不需要|排除|避免|去掉|取消|不采用|不选用?|切忌|而非|而不是)"
    r"(?!超过|高于|大于|低于|小于|少于|足|够)",
    re.I,
)

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "双": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十二": 12}

# 螺旋桨翼型映射（与 app/airfoils.py 保持同步）
PROP_AIRFOIL_PATTERNS: list[tuple[str, str]] = [
    (r"naca\s*4412", "naca4412"), (r"naca\s*4415", "naca4415"),
    (r"naca\s*4418", "naca4418"), (r"naca\s*2412", "naca2412"),
    (r"naca\s*2415", "naca2415"), (r"naca\s*6412", "naca6412"),
    (r"naca\s*0012", "naca0012"), (r"naca\s*0015", "naca0015"),
    (r"naca\s*0018", "naca0018"), (r"naca\s*23012", "naca23012"),
    (r"clark\s*-?\s*y", "clarky"), (r"raf\s*-?\s*38", "raf38"),
    (r"raf\s*-?\s*6", "raf6"), (r"(?:eppler|e)\s*-?\s*193", "e193"),
    (r"(?:eppler|e)\s*-?\s*195", "e195"), (r"(?:eppler|e)\s*-?\s*387", "e387"),
    (r"s\s*-?\s*1223", "s1223"), (r"naca\s*16|openvsp(?=\s*(?:默认)?翼型)|翼型\s*openvsp", "openvsp"),
]

# 飞行器翼型映射（与 app/aircraft_airfoils.py 保持同步）
AIRCRAFT_AIRFOIL_PATTERNS: list[tuple[str, str]] = [
    (r"naca\s*4412", "naca4412"), (r"naca\s*4415", "naca4415"),
    (r"naca\s*4418", "naca4418"), (r"naca\s*2412", "naca2412"),
    (r"naca\s*2415", "naca2415"), (r"naca\s*23012", "naca23012"),
    (r"naca\s*23015", "naca23015"), (r"naca\s*23018", "naca23018"),
    (r"naca\s*0012", "naca0012"), (r"naca\s*0015", "naca0015"),
    (r"naca\s*0009", "naca0009"), (r"naca\s*65.?412", "naca65412"),
    (r"naca\s*66.?415", "naca662415"), (r"naca\s*64.?412", "naca6412"),
    (r"fx\s*63.?137", "fx63137"), (r"fx\s*74.?cl5.?140", "fx74cl5140"),
    (r"fx\s*60.?126", "fx60126"), (r"(?:eppler|e)\s*-?\s*197", "e197"),
    (r"g[oö]\s*417", "go417a"), (r"clark\s*-?\s*y", "clarky"),
    (r"raf\s*-?\s*6", "raf6"), (r"(?:eppler|e)\s*-?\s*193", "e193"),
    (r"(?:eppler|e)\s*-?\s*387", "e387"), (r"s\s*-?\s*1223", "s1223"),
    (r"mh\s*-?\s*45", "mh45"), (r"mh\s*-?\s*60", "mh60"),
    (r"hs\s*-?\s*522", "hs522"),
]
# 动态补充 aircraft_airfoils 中其余注册键
for _af in getattr(aircraft_airfoils, "AIRCRAFT_AIRFOILS", []):
    _k = str(_af.get("key") or "").strip().lower()
    if _k and not any(k == _k for _, k in AIRCRAFT_AIRFOIL_PATTERNS):
        AIRCRAFT_AIRFOIL_PATTERNS.append((re.escape(_k), _k))


def _item(value: Any, *, op: str = "eq", source: str = "explicit",
          unit_raw: str = "", evidence: str = "", confidence: float = 0.95,
          vmin: float | None = None, vmax: float | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "value": value,
        "op": op,
        "source": source,
        "unit_raw": unit_raw,
        "evidence": evidence[:80],
        "confidence": round(float(confidence), 3),
    }
    if vmin is not None:
        out["min"] = vmin
    if vmax is not None:
        out["max"] = vmax
    return out


def _length_to_m(val: float, unit: str | None, *, default_unit: str = "m") -> tuple[float, str]:
    u = (unit or "").strip().lower()
    if not u:
        u = default_unit
    if u in ("mm", "毫米"):
        return val * 0.001, "mm"
    if u in ("cm", "厘米", "公分"):
        return val * 0.01, "cm"
    if u in ("in", "inch", "inches", "英寸", "寸", '"', "″"):
        return val * 0.0254, "in"
    if u in ("ft", "feet", "英尺", "尺"):
        return val * 0.3048, "ft"
    if u in ("km", "公里", "千米"):
        return val * 1000.0, "km"
    return val, "m"


def _speed_to_ms(val: float, unit: str | None, *, altitude_m: float = 500.0) -> tuple[float, str]:
    u = (unit or "").strip().lower().replace(" ", "")
    if u in ("km/h", "kmh", "kph", "公里/小时", "公里每小时", "千米/小时", "千米每小时", "公里/时"):
        return val / 3.6, "km/h"
    if u in ("kt", "kts", "kn", "knot", "knots", "节"):
        return val * 0.514444, "kt"
    if u in ("mph", "英里/小时"):
        return val * 0.44704, "mph"
    if u in ("ma", "mach", "马赫"):
        a = float(air.atmosphere(altitude_m)["sound_speed_ms"])
        return val * a, "Ma"
    return val, "m/s"


def _mass_to_kg(val: float, unit: str | None) -> tuple[float, str]:
    u = (unit or "").strip().lower()
    if u in ("g", "克"):
        return val * 0.001, "g"
    if u in ("t", "吨", "ton", "tons"):
        return val * 1000.0, "t"
    if u in ("斤",):
        return val * 0.5, "斤"
    if u in ("lb", "lbs", "磅"):
        return val * 0.45359237, "lb"
    return val, "kg"


def _force_to_n(val: float, unit: str | None) -> tuple[float, str]:
    u = (unit or "").strip().lower()
    if u in ("kn", "千牛"):
        return val * 1000.0, "kN"
    if u in ("kgf", "公斤力", "千克力", "kg", "公斤", "千克"):
        return val * G0, u or "kgf"
    if u in ("gf", "g", "克", "克力"):
        return val * 0.001 * G0, u or "gf"
    if u in ("斤",):
        return val * 0.5 * G0, "斤"
    if u in ("lbf", "lb", "lbs", "磅"):
        return val * 4.4482216, "lbf"
    return val, "N"


def _power_to_w(val: float, unit: str | None) -> tuple[float, str]:
    u = (unit or "").strip().lower()
    if u in ("kw", "千瓦"):
        return val * 1000.0, "kW"
    if u in ("mw", "兆瓦"):
        return val * 1e6, "MW"
    if u in ("hp", "马力", "匹"):
        return val * 745.7, "hp"
    return val, "W"


def _time_to_h(val: float, unit: str | None) -> tuple[float, str]:
    u = (unit or "").strip().lower()
    if u in ("min", "mins", "minute", "minutes", "分", "分钟"):
        return val / 60.0, "min"
    if u in ("s", "sec", "秒"):
        return val / 3600.0, "s"
    return val, "h"


def _detect_op(prefix: str, suffix: str = "") -> str:
    """结合数值前后缀判断等式/上限/下限语义，优先采用结束位置最靠后且词最长的完整标记。"""
    p = (prefix or "").lower()[-16:]
    s = (suffix or "").lower()[:8]
    best_op = "eq"
    best_rank = (-1, -1)  # (end_pos, marker_len) -> 结束位置相同时优先更长的完整词（如“不小于”优先于“小于”）
    for op, markers in (("le", _UPPER_MARKERS), ("ge", _LOWER_MARKERS)):
        for mk in markers:
            pos = p.rfind(mk)
            if pos >= 0:
                rank = (pos + len(mk), len(mk))
                if rank > best_rank:
                    best_rank = rank
                    best_op = op
    if best_op != "eq":
        return best_op
    s_best_rank = (10**9, 0)  # (start_pos, -marker_len)
    for op, markers in (("le", ("以内", "以下")), ("ge", ("以上",))):
        for mk in markers:
            pos = s.find(mk)
            if pos >= 0:
                rank = (pos, -len(mk))
                if rank < s_best_rank:
                    s_best_rank = rank
                    best_op = op
    return best_op


def _split_clauses_with_negation(text: str) -> tuple[list[str], list[str]]:
    """按标点与转折词切分为正面子句列表和否定片段列表。"""
    raw_clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(text) if c.strip()]
    positive: list[str] = []
    negated: list[str] = []
    # 子句内再按“不要/不用...改用/改为/换成...”切分
    contrast_re = re.compile(r"(?:但是|但|改为|改用|换成|改为采用|而是|而用|推荐用|采用)")
    for clause in raw_clauses:
        parts = [p.strip() for p in contrast_re.split(clause) if p.strip()]
        for part in parts:
            # 识别否定片段：如“不要飞翼也不要鸭翼”
            m_neg = _NEG_PREFIX_RE.search(part)
            if m_neg:
                before = part[:m_neg.start()].strip()
                after = part[m_neg.start():].strip()
                if before:
                    positive.append(before)
                # 若否定后半句不含正面转折，则整个归入 negated；但若含“不要高于 5000 rpm”（不等式），保留在 positive！
                if re.search(r"不要(?:高于|超过|大于|低于|小于|少于)", after):
                    positive.append(after)
                else:
                    negated.append(after)
            else:
                positive.append(part)
    return positive, negated


def _merge_bound_or_eq(store: dict[str, dict[str, Any]], key: str,
                       val: float, op: str, *, unit_raw: str = "",
                       evidence: str = "", source: str = "explicit",
                       confidence: float = 0.95) -> None:
    """将等式/上限/下限智能合并进同一参数约束（如 同时存在 `≤5000 rpm` 和 `4200 rpm`）。"""
    existing = store.get(key)
    if existing is None:
        item = _item(val, op=op, source=source, unit_raw=unit_raw,
                     evidence=evidence, confidence=confidence)
        if op == "le":
            item["max"] = val
        elif op == "ge":
            item["min"] = val
        store[key] = item
        return
    # 若新来的是 eq，而已有的是 le/ge，则以 eq 为主值并保留边界！
    if op == "eq" and existing.get("op") in ("le", "ge", "range"):
        vmin = existing.get("min")
        vmax = existing.get("max")
        item = _item(val, op="eq", source=source, unit_raw=unit_raw,
                     evidence=f"{existing.get('evidence', '')}; {evidence}".strip("; "),
                     confidence=max(confidence, existing.get("confidence", 0.9)),
                     vmin=vmin, vmax=vmax)
        store[key] = item
        return
    # 若已有的是 eq，新来的是 le/ge，则给已有约束补上边界而不覆盖主值！
    if existing.get("op") == "eq" and op == "le":
        existing["max"] = val if existing.get("max") is None else min(existing["max"], val)
        existing["evidence"] = f"{existing.get('evidence', '')}; {evidence}".strip("; ")[:80]
        return
    if existing.get("op") == "eq" and op == "ge":
        existing["min"] = val if existing.get("min") is None else max(existing["min"], val)
        existing["evidence"] = f"{existing.get('evidence', '')}; {evidence}".strip("; ")[:80]
        return
    # 同时存在 le 和 ge → 合成 range
    if (existing.get("op") == "ge" and op == "le") or (existing.get("op") == "le" and op == "ge"):
        vmin = existing.get("min") if op == "le" else val
        vmax = val if op == "le" else existing.get("max")
        mid = 0.5 * ((vmin or val) + (vmax or val))
        store[key] = _item(mid, op="range", source=source, unit_raw=unit_raw,
                           evidence=f"{existing.get('evidence', '')}; {evidence}".strip("; "),
                           confidence=confidence, vmin=vmin, vmax=vmax)
        return
    # 同类型优先保留置信度更高的
    if confidence >= existing.get("confidence", 0.0):
        item = _item(val, op=op, source=source, unit_raw=unit_raw,
                     evidence=evidence, confidence=confidence)
        if op == "le":
            item["max"] = val
        elif op == "ge":
            item["min"] = val
        store[key] = item


# ===================================================================== 螺旋桨 NL 解析
_LEN_U = r"(mm|毫米|cm|厘米|公分|in(?:ch|ches)?|英寸|寸|ft|英尺|m|米)"
_ALT_U = r"(km|公里|千米|ft|英尺|m|米)"
_SPD_U = r"(km/h|kph|kmh|公里/小时|公里每小时|千米/小时|kt|kts|knot|knots|节|mph|m/s|mps|米/秒|米每秒|ma|mach|马赫)"
_FORCE_U = r"(kN|千牛|N|牛顿|牛|kgf|公斤力|千克力|kg|公斤|千克|gf|g|克|斤|lbf|lb|磅)"
_POWER_U = r"(kW|千瓦|MW|兆瓦|W|瓦特|瓦|hp|马力|匹)"
_OP_PRE = r"(?:(?:不要|不)?(?:超过|高于|大于|低于|小于|少于)|最多|至多|至少|最少|上限|下限|最大|最小|<=|>=|≤|≥|<|>|约|为|达到|输出|需要|要求|目标(?:为)?|在|以|:|：|=|\s){0,12}"


def _prop_clauses(text: str, modifying: bool) -> tuple[list[str], list[str]]:
    # 数值赋值中的“改为”不是转折，分句会丢失数值对应的字段名。
    assignment = r"(?:调整|修改|调|改|设|降|提高|降低|变)(?:为|到|至|成)"
    text = re.sub(r"从\s*[-+]?\d+(?:\.\d+)?\s*[A-Za-z/米毫厘英寸转叶度]*\s*(?=" + assignment + ")", "", text)
    text = re.sub(assignment + r"(?=\s*[-+]?\d)", "为", text)
    if modifying:
        text = re.sub(r"(?<=间距|桨距|螺距|直径|转速|速度|海拔|高度|叶数)(?:到|至)(?=\s*\d)", "为", text)
    positive, negative = _split_clauses_with_negation(text)
    if modifying:
        positive = [c for c in positive if not re.search(
            r"^(?:保留|沿用|维持|保持|不改|不调整)(?!.*(?:改为|调整到|设为))|^[^0-9]*(?:不变|照旧|保持原样)$", c
        )]
    return positive, negative


def _parse_propeller_deterministic(prompt: str,
                                   previous_design: dict[str, Any] | None = None) -> dict[str, Any]:
    text = str(prompt or "").strip()
    pos_clauses, neg_clauses = _prop_clauses(text, bool(previous_design))
    pos_text = "，".join(pos_clauses)

    constraints: dict[str, dict[str, Any]] = {}
    shape: dict[str, float] = {}
    system_specs: dict[str, Any] = {}
    comparison: dict[str, Any] = {"enabled": False}
    assumptions: list[str] = []
    conflicts: list[dict[str, Any]] = []
    clarifying: list[str] = []

    # ---- 0) 对比模式识别（如“对比 2 叶与 4 叶”、“比较 18 寸和 20 寸”、“电动和油动对比”）
    if re.search(r"对比|比较|pk|vs\.?|差异|两种方案|多种方案", text, re.I):
        m_cmp_b = re.search(
            r"(\d{1,2}|[二两三四五六八])\s*叶\s*(?:与|和|跟|vs\.?|与|对比|及)\s*(\d{1,2}|[二两三四五六八])\s*叶",
            text, re.I,
        )
        if m_cmp_b:
            b1 = _CN_DIGITS.get(m_cmp_b.group(1), int(m_cmp_b.group(1)) if m_cmp_b.group(1).isdigit() else 2)
            b2 = _CN_DIGITS.get(m_cmp_b.group(2), int(m_cmp_b.group(2)) if m_cmp_b.group(2).isdigit() else 4)
            comparison = {"enabled": True, "axis": "blade_count", "values": [b1, b2],
                          "label": f"{b1}叶 vs {b2}叶"}
        else:
            m_cmp_d = re.search(
                _NUM + r"\s*" + _LEN_U + r"\s*(?:与|和|跟|vs\.?)\s*" + _NUM + r"\s*" + _LEN_U,
                text, re.I,
            )
            if m_cmp_d:
                d1, _ = _length_to_m(float(m_cmp_d.group(1)), m_cmp_d.group(2))
                d2, _ = _length_to_m(float(m_cmp_d.group(3)), m_cmp_d.group(4))
                comparison = {"enabled": True, "axis": "diameter_m",
                              "values": [round(d1, 5), round(d2, 5)],
                              "label": f"D={d1:.3f}m vs D={d2:.3f}m"}
            elif re.search(r"单桨.*(?:共轴|同轴)|(?:共轴|同轴).*单桨", text, re.I):
                comparison = {"enabled": True, "axis": "rotor_config",
                              "values": ["single", "coaxial"], "label": "单桨 vs 共轴双桨"}
            elif re.search(r"电动.*油动|油动.*电动", text, re.I):
                comparison = {"enabled": True, "axis": "prop_type",
                              "values": ["electric", "fuel"], "label": "电动桨 vs 油动桨"}

    # ---- 1) 航模简写 DxP（如 15x5.5, 20×12, 18*10E）
    for clause in pos_clauses:
        m_dxp = re.search(
            r"(?<![0-9A-Za-z])(\d{1,2}(?:\.\d+)?)\s*[xX×\*]\s*(\d{1,2}(?:\.\d+)?)(?:[EePpCcFfRr])?(?!\s*(?:mm|cm|m|kg|N|W|rpm|叶|人))",
            clause,
        )
        if m_dxp:
            d_in = float(m_dxp.group(1))
            p_in = float(m_dxp.group(2))
            if 2.0 <= d_in <= 60.0 and 1.0 <= p_in <= 45.0:
                _merge_bound_or_eq(constraints, "diameter_m", d_in * 0.0254, "eq",
                                   unit_raw="in(DxP)", evidence=m_dxp.group(0), confidence=0.96)
                _merge_bound_or_eq(constraints, "pitch_m", p_in * 0.0254, "eq",
                                   unit_raw="in(DxP)", evidence=m_dxp.group(0), confidence=0.96)
                break

    # ---- 2) 海拔高度（含“海平面”）
    for clause in pos_clauses:
        if re.search(r"海平面|零海拔|0\s*海拔", clause):
            _merge_bound_or_eq(constraints, "altitude_m", 0.0, "eq",
                               unit_raw="m", evidence="海平面(0m)", confidence=0.98)
        for pat in (
            r"(?:海拔|高原|飞行高度|巡航高度|工作高度|高度)\s*" + _OP_PRE + _NUM + r"\s*" + _ALT_U + r"?",
            _NUM + r"\s*" + _ALT_U + r"\s*(?:海拔|高原|高空|高度)",
        ):
            for m in re.finditer(pat, clause, re.I):
                val = float(m.group(1))
                unit = m.group(2) if m.lastindex and m.lastindex >= 2 else "m"
                alt_m, u_raw = _length_to_m(val, unit, default_unit="m")
                _merge_bound_or_eq(constraints, "altitude_m", alt_m, "eq",
                                   unit_raw=u_raw, evidence=m.group(0), confidence=0.95)
                break

    # ---- 3) 共轴双桨与间距
    if re.search(r"(?:共轴|同轴)(?!间距)|对转|双桨反转|coaxial", pos_text, re.I) or (
        not previous_design and "共轴间距" in pos_text
    ):
        constraints["rotor_config"] = _item("coaxial", op="eq", evidence="共轴双桨", confidence=0.98)
    elif re.search(r"(?:改为|改成|换成|采用)单桨|单桨构型|single", text, re.I) and re.search(r"单桨|single", pos_text, re.I):
        constraints["rotor_config"] = _item("single", evidence="单桨")
    if "rotor_config" in constraints or previous_design:
        for clause in pos_clauses:
            m_sp = re.search(
                r"(?:上下桨?间距|桨盘间距|共轴间距|双桨间距|间距)\s*" + _OP_PRE + _NUM + r"\s*" + _LEN_U + r"?",
                clause, re.I,
            )
            if m_sp:
                sp_m, u_raw = _length_to_m(float(m_sp.group(1)), m_sp.group(2), default_unit="m")
                _merge_bound_or_eq(constraints, "coaxial_spacing_m", sp_m, "eq",
                                   unit_raw=u_raw, evidence=m_sp.group(0), confidence=0.95)

    # ---- 4) 前飞 / 巡航来流速度 vinf_ms（先确定本轮有效海拔，未显式指定时继承上一轮设计海拔）
    _alt_val = (constraints.get("altitude_m") or {}).get("value")
    if _alt_val is None and isinstance(previous_design, dict) and previous_design.get("altitude_m") is not None:
        _alt_val = previous_design.get("altitude_m")
    alt_cur = float(_alt_val) if _alt_val is not None else 500.0
    for clause in pos_clauses:
        for pat in (
            r"(?:巡航速度|前飞速度|飞行速度|来流速度|空速|前飞|来流|巡航|vinf|v_inf)\s*(?!高度)" + _OP_PRE + _NUM + r"\s*" + _SPD_U,
            r"(?:以|在)\s*" + _NUM + r"\s*" + _SPD_U + r"\s*(?:巡航|前飞|飞行)",
        ):
            m_v = re.search(pat, clause, re.I)
            if m_v:
                v_ms, u_raw = _speed_to_ms(float(m_v.group(1)), m_v.group(2), altitude_m=alt_cur)
                _merge_bound_or_eq(constraints, "vinf_ms", v_ms, "eq",
                                   unit_raw=u_raw, evidence=m_v.group(0), confidence=0.95)
                break

    # ---- 5) 直径（含上下限不等式 + 尺寸短语）
    for clause in pos_clauses:
        matched_d = False
        # 若子句里同时出现多个无关键词英寸数（如“20英寸 4叶 12英寸 的桨”），第一个为直径、第二个为桨距
        bare_inches = list(re.finditer(r"(?<!桨距)(?<!螺距)(?<!间距)(?<!pitch)" + _NUM + r"\s*(英寸|寸|in(?:ch|ches)?)\b", clause, re.I))
        if len(bare_inches) >= 2 and not re.search(r"直径|桨径|桨距|螺距|pitch", clause, re.I):
            d_m, du = _length_to_m(float(bare_inches[0].group(1)), bare_inches[0].group(2))
            p_m, pu = _length_to_m(float(bare_inches[1].group(1)), bare_inches[1].group(2))
            _merge_bound_or_eq(constraints, "diameter_m", d_m, "eq", unit_raw=du, evidence=bare_inches[0].group(0), confidence=0.92)
            _merge_bound_or_eq(constraints, "pitch_m", p_m, "eq", unit_raw=pu, evidence=bare_inches[1].group(0), confidence=0.90)
            continue
        for pat in (
            r"(?:单桨)?(?:螺旋桨|桨盘|旋翼)?(?:直径|桨径|尺寸|外径|(?<![A-Za-z])D)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _LEN_U + r"?",
            r"(" + _OP_PRE + r")" + _NUM + r"\s*(in(?:ch|ches)?|英寸|寸)\s*(?:的)?(?:[2-9二两三四五六八]叶)?(?:碳纤维|电动|油动|竞速|穿越机|悬停|多旋翼|固定翼|共轴)?(?:螺旋桨|桨叶|桨|旋翼)",
        ):
            for m in re.finditer(pat, clause, re.I):
                pre = m.group(1) or ""
                if re.search(r"(?:桨距|螺距|间距|pitch)\s*$", clause[:m.start()], re.I):
                    continue
                val = float(m.group(2))
                unit = m.group(3)
                # 避免把 "D=120" 未带单位误当 120m，大数默认 mm；显式带单位则严格换算
                if not unit:
                    unit = "mm" if val > 10.0 else "m"
                d_m, u_raw = _length_to_m(val, unit)
                suffix = clause[m.end():m.end() + 8]
                op = _detect_op(pre, suffix)
                _merge_bound_or_eq(constraints, "diameter_m", d_m, op,
                                   unit_raw=u_raw, evidence=m.group(0), confidence=0.95)
                matched_d = True
            if matched_d:
                break
        if not matched_d and "diameter_m" not in constraints:
            # 兜底：子句里孤立的 “20 英寸” / “5 寸” 且不紧跟螺距/桨距/间距
            m_in = re.search(
                r"(?<!桨距)(?<!螺距)(?<!间距)(?<!pitch)\s*" + _NUM + r"\s*(英寸|寸|in(?:ch|ches)?)\b",
                clause, re.I,
            )
            if m_in and not re.search(r"桨距|螺距|pitch|间距", clause[:m_in.start()][-8:], re.I):
                d_m, u_raw = _length_to_m(float(m_in.group(1)), m_in.group(2))
                op = _detect_op(clause[max(0, m_in.start() - 12):m_in.start()], clause[m_in.end():m_in.end() + 8])
                _merge_bound_or_eq(constraints, "diameter_m", d_m, op,
                                   unit_raw=u_raw, evidence=m_in.group(0), confidence=0.88)

    # ---- 6) 桨距 / 螺距
    for clause in pos_clauses:
        m_p = re.search(
            r"(?:桨距|螺距|几何螺距|pitch)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _LEN_U + r"?",
            clause, re.I,
        )
        if m_p:
            pre = m_p.group(1) or ""
            val = float(m_p.group(2))
            unit = m_p.group(3)
            if not unit:
                unit = "mm" if val > 10.0 else "m"
            p_m, u_raw = _length_to_m(val, unit)
            op = _detect_op(pre, clause[m_p.end():m_p.end() + 8])
            _merge_bound_or_eq(constraints, "pitch_m", p_m, op,
                               unit_raw=u_raw, evidence=m_p.group(0), confidence=0.95)

    # ---- 7) 叶片数（严格避开被否定的子句）
    for clause in pos_clauses:
        if comparison.get("enabled") and comparison.get("axis") == "blade_count":
            # 对比场景保留首个值作基准，同时在 comparison 中保留完整列表
            b0 = int(comparison["values"][0])
            _merge_bound_or_eq(constraints, "blade_count", b0, "eq",
                               unit_raw="B", evidence=comparison["label"], confidence=0.95)
            break
        m_b = re.search(
            r"(?:单桨)?(\d{1,2}|[二两三四五六七八九十])\s*(?:叶|叶片|片桨叶|桨叶|B\b|blades?)",
            clause, re.I,
        )
        if not m_b:
            m_b = re.search(r"(?:叶片数|叶数|桨叶数)\s*(?:改为|变成|改成|[为约:=])?\s*(\d{1,2}|[二两三四五六七八九十])", clause, re.I)
        if m_b:
            raw_b = m_b.group(1)
            b_val = _CN_DIGITS.get(raw_b, int(raw_b) if raw_b.isdigit() else 3)
            if 2 <= b_val <= 12:
                _merge_bound_or_eq(constraints, "blade_count", b_val, "eq",
                                   unit_raw="B", evidence=m_b.group(0), confidence=0.96)

    # ---- 8) 转速 RPM（区分上限如“不要高于 5000 rpm”与工作点“在 4200 rpm”，并兼容口语“8000转”）
    for clause in pos_clauses:
        for pat in (
            r"(?:转速|额定转速|工作转速|悬停转速|rpm)\s*(" + _OP_PRE + r")" + _NUM + r"\s*(?:rpm|r/min|转/分|转每分|转(?![向弯速矩子动轴角换移]))?",
            r"(" + _OP_PRE + r")" + _NUM + r"\s*(?:rpm|r/min|转/分|转每分|转(?![向弯速矩子动轴角换移]))",
        ):
            for m in re.finditer(pat, clause, re.I):
                pre = m.group(1) or ""
                val = float(m.group(2))
                if val < 100.0 or val > 60000.0:
                    continue
                suffix = clause[m.end():m.end() + 8]
                op = _detect_op(pre, suffix)
                _merge_bound_or_eq(constraints, "rpm", val, op,
                                   unit_raw="rpm", evidence=m.group(0), confidence=0.95)

    # ---- 9) 电池节数 + 电机 KV → 物理推导工作 RPM
    m_cell = re.search(r"(\d{1,2})\s*[sS]\s*(?:锂?电池|电芯|锂电|电池|供电)?", pos_text)
    m_kv = re.search(r"(\d{2,5})\s*[kK][vV]\b", pos_text)
    if m_cell and m_kv:
        cells = int(m_cell.group(1))
        kv = float(m_kv.group(1))
        if 1 <= cells <= 24 and 30 <= kv <= 10000:
            v_nom = cells * 3.7
            rpm_est = round(v_nom * kv * 0.80 / 50.0) * 50.0
            system_specs.update({"battery_s": cells, "voltage_v": round(v_nom, 2), "motor_kv": kv,
                                 "derived_rpm": rpm_est})
            if "rpm" not in constraints:
                constraints["rpm"] = _item(
                    rpm_est, op="eq", source="derived", unit_raw="rpm(KV)",
                    evidence=f"{cells}S({v_nom:.1f}V)×{kv:.0f}KV×0.80≈{rpm_est:.0f}rpm",
                    confidence=0.82,
                )
                assumptions.append(f"由 {cells}S 电池({v_nom:.1f}V) 与 {kv:.0f}KV 电机按 80% 负载效率推导工作转速 ≈ {rpm_est:.0f} rpm")

    # ---- 10) 目标推力 / 拉力（含各种语序与单位）
    for clause in pos_clauses:
        for pat in (
            r"(?:目标|单桨|悬停|巡航|静态|最大|额定)?(?:总)?(?:推力|拉力|升力)\s*(?:目标)?\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _FORCE_U,
            r"(" + _OP_PRE + r")" + _NUM + r"\s*" + _FORCE_U + r"\s*(?:的)?(?:单桨|悬停|巡航|静态|最大|额定)?(?:总)?(?:推力|拉力|升力)",
        ):
            for m in re.finditer(pat, clause, re.I):
                pre = m.group(1) or ""
                val = float(m.group(2))
                unit = m.group(3)
                t_n, u_raw = _force_to_n(val, unit)
                suffix = clause[m.end():m.end() + 8]
                op = _detect_op(pre, suffix)
                _merge_bound_or_eq(constraints, "target_thrust_n", t_n, op,
                                   unit_raw=u_raw, evidence=m.group(0), confidence=0.95)

    # ---- 11) 多旋翼系统级重量 → 单桨悬停/满载推力折算
    m_mr = re.search(r"([23468二双三四六八])\s*(?:旋翼|轴)(?:无人机|植保|物流|飞行器|多旋翼)?", pos_text)
    if m_mr:
        rc_raw = m_mr.group(1)
        rotor_count = _CN_DIGITS.get(rc_raw, int(rc_raw) if rc_raw.isdigit() else 4)
        system_specs["rotor_count"] = rotor_count
        m_wt = re.search(
            r"(?:起飞总重|最大起飞重量|起飞重量|总重|全重|起飞质量|MTOW)\s*[为约达:=]?\s*" + _NUM + r"\s*(kg|公斤|千克|g|克|斤|lb|磅)?",
            pos_text, re.I,
        )
        if not m_wt:
            m_wt = re.search(
                r"(?<![a-zA-Z0-9])" + _NUM + r"\s*(kg|公斤|千克|斤|lb|磅)\s*(?:级|的)?(?:多旋翼|四旋翼|六旋翼|八旋翼|四轴|六轴|八轴|[23468]轴|无人机|植保机|飞行器|悬停)",
                pos_text, re.I,
            )
        if m_wt:
            mtow_kg, _ = _mass_to_kg(float(m_wt.group(1)), m_wt.group(2))
            system_specs["system_mtow_kg"] = round(mtow_kg, 4)
            per_hover_n = mtow_kg * G0 / max(rotor_count, 1)
            system_specs["per_rotor_hover_thrust_n"] = round(per_hover_n, 3)
            m_twr_max = re.search(r"(?:满油门|最大|峰值)推重比\s*[为约达:=]?\s*" + _NUM, pos_text)
            if m_twr_max:
                twr_max = float(m_twr_max.group(1))
                system_specs["twr_max"] = twr_max
                system_specs["per_rotor_max_thrust_n"] = round(per_hover_n * twr_max, 3)
            if "target_thrust_n" not in constraints:
                constraints["target_thrust_n"] = _item(
                    round(per_hover_n, 3), op="eq", source="derived", unit_raw="N(单桨悬停)",
                    evidence=f"{rotor_count}旋翼总重{mtow_kg:g}kg→单桨悬停{per_hover_n:.2f}N",
                    confidence=0.88,
                )
                assumptions.append(
                    f"由 {rotor_count} 旋翼总重 {mtow_kg:g} kg 推导单桨悬停推力 = {per_hover_n:.2f} N"
                    + (f"（满油门推重比 {system_specs['twr_max']:g} 时单桨峰值 {system_specs['per_rotor_max_thrust_n']:.1f} N）"
                       if "twr_max" in system_specs else "")
                )

    # ---- 12) 目标功率 / 功率上限（含 kW / W / hp，区分 ≤ 上限 vs 等式；严格排除“功率载荷”）
    for clause in pos_clauses:
        clause_no_pl = re.sub(r"(?:(?:" + _NUM + r"\s*" + _POWER_U + r"\s*)?功率载荷(?:\s*" + _OP_PRE + _NUM + r"\s*" + _POWER_U + r")?)", " ", clause, flags=re.I)
        for pat in (
            r"(?:目标|轴|输入|单桨|电机|最大|额定)?功率(?!载荷)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _POWER_U,
            r"(" + _OP_PRE + r")" + _NUM + r"\s*" + _POWER_U + r"\s*(?:的)?(?:轴|输入|单桨|最大)?功率(?!载荷)",
        ):
            for m in re.finditer(pat, clause_no_pl, re.I):
                pre = m.group(1) or ""
                val = float(m.group(2))
                unit = m.group(3)
                p_w, u_raw = _power_to_w(val, unit)
                suffix = clause_no_pl[m.end():m.end() + 8]
                op = _detect_op(pre, suffix)
                _merge_bound_or_eq(constraints, "target_power_w", p_w, op,
                                   unit_raw=u_raw, evidence=m.group(0), confidence=0.95)

    # ---- 13) 叶尖马赫数上限 & 静音降噪 / 外形意图
    m_mach = re.search(
        r"(?:叶尖马赫数?|马赫数?|tip\s*mach)\s*(" + _OP_PRE + r")" + _NUM,
        pos_text, re.I,
    )
    if m_mach:
        mach_v = float(m_mach.group(2))
        if 0.05 <= mach_v <= 0.99:
            op = _detect_op(m_mach.group(1) or "", pos_text[m_mach.end():m_mach.end() + 8])
            if op == "eq":
                op = "le"
            _merge_bound_or_eq(constraints, "tip_mach", mach_v, op,
                               unit_raw="Ma", evidence=m_mach.group(0), confidence=0.95)

    if re.search(r"低噪|静音|降噪|低噪声|安静|低音", pos_text):
        shape["sweep_tip"] = 0.08
        shape["skew_tip"] = 8.0
        shape["chord_tip"] = 0.78
        if "tip_mach" not in constraints:
            constraints["tip_mach"] = _item(0.35, op="le", source="derived", unit_raw="Ma",
                                            evidence="低噪静音诉求→叶尖Ma≤0.35", confidence=0.85, vmax=0.35)
        assumptions.append("识别到低噪/静音需求：限制叶尖马赫数 ≤ 0.35 并引入叶尖后掠（sweep_tip=0.08, skew_tip=8°）与窄尖弦长（0.78×）降噪")
    if re.search(r"后掠|桨尖后掠|镰刀", pos_text):
        m_sw = re.search(r"后掠\s*[角为约:=]?\s*" + _NUM + r"\s*(?:度|°)?", pos_text)
        if m_sw:
            deg_v = min(15.0, float(m_sw.group(1)))
            shape["skew_tip"] = deg_v
            shape["sweep_tip"] = round(min(0.14, max(0.04, deg_v / 120.0)), 3)
        else:
            shape["sweep_tip"] = max(shape.get("sweep_tip", 0.0), 0.10)
            shape["skew_tip"] = max(shape.get("skew_tip", 0.0), 10.0)

    # ---- 14) 桨型（电动/油动/直升机）与翼型
    low_pos = re.sub(r"旋翼\s*(?:气动|计算|求解|分析|仿真|模拟)", "", pos_text.lower())
    if re.search(r"电动\s*(?:螺旋)?桨", low_pos):
        constraints["prop_type"] = _item("electric", evidence="电动桨")
    elif re.search(r"(?:油动|燃油)\s*(?:螺旋)?桨", low_pos):
        constraints["prop_type"] = _item("fuel", evidence="油动桨")
    elif any(k in low_pos for k in ("直升机", "尾桨", "helicopter", "evtol", "垂起")):
        constraints["prop_type"] = _item("helicopter", op="eq", evidence="helicopter", confidence=0.95)
    elif "旋翼" in low_pos and not re.search(r"多旋翼|四旋翼|六旋翼|八旋翼|穿越机", pos_text):
        constraints["prop_type"] = _item("helicopter", op="eq", evidence="helicopter", confidence=0.90)
    elif any(k in low_pos for k in ("油动", "活塞", "发动机", "燃油", "fuel")):
        constraints["prop_type"] = _item("fuel", op="eq", evidence="fuel", confidence=0.92)
    elif any(k in low_pos for k in ("电动", "无刷", "锂电", "穿越机", "多旋翼", "植保", "物流", "electric")):
        constraints["prop_type"] = _item("electric", op="eq", evidence="electric", confidence=0.92)

    for pat, af_key in PROP_AIRFOIL_PATTERNS:
        m_af = re.search(pat, pos_text, re.I)
        if m_af:
            constraints["airfoil"] = _item(af_key, op="eq", evidence=m_af.group(0), confidence=0.96)
            break

    # ---- 15) 优化目标识别
    opt_obj = None
    if re.search(r"最高悬停效率|最大\s*fom|最高\s*fom|悬停效率最高|追求.*效率|最高效率|效率尽量高", pos_text, re.I):
        opt_obj = "max_fom"
    elif re.search(r"功耗最低|功率最小|最省电|降低功耗|尽量省电", pos_text, re.I):
        opt_obj = "min_power_at_thrust"
    elif re.search(r"推力最大|拉力最大|最大推力", pos_text, re.I):
        opt_obj = "max_thrust_at_power"
    elif re.search(r"低噪|静音|降噪", pos_text):
        opt_obj = "low_noise"
    if opt_obj:
        constraints["optimize_objective"] = _item(opt_obj, op="target_max", evidence=opt_obj, confidence=0.9)

    # ---- 16) 物理冲突与合理性校验
    d_c = constraints.get("diameter_m")
    r_c = constraints.get("rpm")
    t_c = constraints.get("target_thrust_n")
    m_c = constraints.get("tip_mach")
    if d_c and r_c and d_c.get("op") == "eq" and r_c.get("op") == "eq":
        a_snd = float(air.atmosphere(alt_cur)["sound_speed_ms"])
        tm = (float(r_c["value"]) * 2.0 * math.pi / 60.0) * (float(d_c["value"]) / 2.0) / a_snd
        if tm > 0.90:
            conflicts.append({
                "code": "tip_mach_supersonic",
                "severity": "error",
                "message": f"直径 {d_c['value']:.3f}m 与转速 {r_c['value']:.0f}rpm 组合导致叶尖马赫数 Ma={tm:.2f} > 0.90（强激波/结构失效风险）",
            })
            clarifying.append("当前直径与转速组合叶尖接近或超过音速，是否允许自动降低转速或减小直径？")
        elif m_c and m_c.get("max") and tm > float(m_c["max"]) + 0.02:
            conflicts.append({
                "code": "tip_mach_exceeds_limit",
                "severity": "warn",
                "message": f"指定转速下叶尖 Ma={tm:.3f} 超出上限 {m_c['max']:.2f}，建议降速至 ≤ {int(m_c['max']*a_snd*60/(math.pi*d_c['value']))} rpm",
            })
    if d_c and t_c and d_c.get("value", 0) > 0:
        area = math.pi * (float(d_c["value"]) / 2.0) ** 2
        dl = float(t_c["value"]) / max(area, 1e-6)
        if dl > 3500.0:
            conflicts.append({
                "code": "extreme_disk_loading",
                "severity": "error",
                "message": f"目标推力 {t_c['value']:.1f} N 对应直径 {d_c['value']:.3f} m 的盘载荷高达 {dl:.0f} Pa（远超常规螺旋桨能力）",
            })
            clarifying.append("目标推力相对所选直径过大，请确认推力是单桨还是整机总推力，或允许增大直径？")

    # ---- 17) 意图分类
    is_modify = bool(previous_design) and bool(
        re.search(r"改[成为到小大高低]|调整|调[小大高低]|降[低到]?|提高|增加|减少|换成|再试|重新|基于上", text)
    )
    if comparison.get("enabled"):
        intent = "compare"
    elif is_modify:
        intent = "modify"
    elif opt_obj and ("target_thrust_n" in constraints or "target_power_w" in constraints or previous_design):
        intent = "optimize"
    elif "target_thrust_n" in constraints or "target_power_w" in constraints:
        intent = "inverse"
    else:
        intent = "forward"

    if not constraints and not previous_design:
        clarifying.append("未识别到明确几何或工况参数，建议提供「目标推力/功率」或「直径、叶数、桨距、转速、海拔」。")

    return {
        "domain": "propeller",
        "prompt": text,
        "intent": intent,
        "constraints": constraints,
        "shape": shape,
        "system_specs": system_specs,
        "comparison": comparison,
        "assumptions": assumptions,
        "conflicts": conflicts,
        "clarifying_questions": clarifying,
        "negated_clauses": neg_clauses,
        "llm_enhanced": False,
    }


# ===================================================================== 飞行器 NL 解析
def _parse_aircraft_deterministic(prompt: str,
                                  previous_design: dict[str, Any] | None = None) -> dict[str, Any]:
    text = str(prompt or "").strip()
    pos_clauses, neg_clauses = _split_clauses_with_negation(text)
    pos_text = "，".join(pos_clauses)

    constraints: dict[str, dict[str, Any]] = {}
    shape: dict[str, float] = {}
    components: dict[str, bool] = {}
    controls: dict[str, bool] = {}
    comparison: dict[str, Any] = {"enabled": False}
    assumptions: list[str] = []
    conflicts: list[dict[str, Any]] = []
    clarifying: list[str] = []

    # ---- 0) 对比意图识别（如“对比常规固定翼与鸭翼布局”）
    if re.search(r"对比|比较|pk|vs\.?|差异|两种方案|多种方案", text, re.I):
        layout_map = [
            (("常规固定翼", "常规布局", "conventional"), "conventional"),
            (("飞翼", "无尾", "flying wing"), "flying_wing"),
            (("串列翼", "串列", "tandem"), "tandem"),
            (("鸭翼", "鸭式", "canard"), "canard"),
        ]
        found_layouts: list[str] = []
        for kws, key in layout_map:
            pos_hits = [pos_text.lower().find(k) for k in kws if k in pos_text.lower()]
            if pos_hits:
                found_layouts.append((min(pos_hits), key))
        found_layouts.sort(key=lambda x: x[0])
        uniq_layouts = []
        for _, k in found_layouts:
            if k not in uniq_layouts:
                uniq_layouts.append(k)
        if len(uniq_layouts) >= 2:
            comparison = {
                "enabled": True,
                "axis": "config",
                "values": uniq_layouts[:3],
                "label": " vs ".join(uniq_layouts[:3]),
            }

    # ---- 1) 构型识别（只在正面子句检索，按最具体匹配并尊重否定子句）
    if comparison.get("enabled") and comparison.get("axis") == "config":
        constraints["config"] = _item(comparison["values"][0], op="eq",
                                      evidence=comparison["label"], confidence=0.95)
    else:
        for kws, key in (
            (("飞翼", "无尾布局", "无尾", "flying wing"), "flying_wing"),
            (("串列翼", "串列双翼", "串列", "tandem"), "tandem"),
            (("鸭翼", "鸭式", "canard"), "canard"),
            (("常规固定翼", "常规布局", "固定翼", "conventional"), "conventional"),
        ):
            if any(k in pos_text.lower() for k in kws):
                constraints["config"] = _item(key, op="eq", evidence=key, confidence=0.95)
                break

    # ---- 2) 海拔 / 巡航高度（必须在巡航速度之前抽取，避免 3000m 巡航高度误当速度）
    for clause in pos_clauses:
        if re.search(r"海平面|零海拔|0\s*海拔", clause):
            _merge_bound_or_eq(constraints, "altitude_m", 0.0, "eq",
                               unit_raw="m", evidence="海平面(0m)", confidence=0.98)
        for pat in (
            r"(?:巡航高度|飞行高度|工作高度|海拔高度|海拔|高度)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _ALT_U + r"?",
            r"(" + _OP_PRE + r")" + _NUM + r"\s*" + _ALT_U + r"\s*(?:巡航高度|飞行高度|海拔|高度|高空)",
        ):
            for m in re.finditer(pat, clause, re.I):
                val = float(m.group(2))
                unit = m.group(3)
                alt_m, u_raw = _length_to_m(val, unit, default_unit="m")
                _merge_bound_or_eq(constraints, "altitude_m", alt_m, "eq",
                                   unit_raw=u_raw, evidence=m.group(0), confidence=0.95)
                break

    _alt_val = (constraints.get("altitude_m") or {}).get("value")
    alt_cur = float(_alt_val) if _alt_val is not None else 500.0

    # ---- 3) 翼展 / 弦长 / 翼面积 / 展弦比
    for clause in pos_clauses:
        # 翼展
        for m in re.finditer(
            r"(?:主翼)?(?:翼展|展长|span)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _LEN_U + r"?",
            clause, re.I,
        ):
            pre = m.group(1) or ""
            val = float(m.group(2))
            unit = m.group(3)
            span_m, u_raw = _length_to_m(val, unit, default_unit="m")
            op = _detect_op(pre, clause[m.end():m.end() + 8])
            _merge_bound_or_eq(constraints, "span_m", span_m, op,
                               unit_raw=u_raw, evidence=m.group(0), confidence=0.96)
        # 弦长
        for m in re.finditer(
            r"(?:平均|主翼)?(?:弦长|chord)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _LEN_U + r"?",
            clause, re.I,
        ):
            pre = m.group(1) or ""
            val = float(m.group(2))
            unit = m.group(3)
            chord_m, u_raw = _length_to_m(val, unit, default_unit="m")
            op = _detect_op(pre, clause[m.end():m.end() + 8])
            _merge_bound_or_eq(constraints, "chord_m", chord_m, op,
                               unit_raw=u_raw, evidence=m.group(0), confidence=0.96)
        # 展弦比
        m_ar = re.search(r"(?:展弦比|(?<![A-Za-z])AR)\s*(" + _OP_PRE + r")" + _NUM, clause, re.I)
        if m_ar:
            ar_val = float(m_ar.group(2))
            if 2.0 <= ar_val <= 35.0:
                op = _detect_op(m_ar.group(1) or "", clause[m_ar.end():m_ar.end() + 8])
                _merge_bound_or_eq(constraints, "aspect_ratio", ar_val, op,
                                   unit_raw="AR", evidence=m_ar.group(0), confidence=0.95)
        # 翼面积
        m_s = re.search(r"(?:翼面积|机翼面积)\s*(" + _OP_PRE + r")" + _NUM + r"\s*(?:m2|m²|平方米)?", clause, re.I)
        if m_s:
            op = _detect_op(m_s.group(1) or "", clause[m_s.end():m_s.end() + 8])
            _merge_bound_or_eq(constraints, "wing_area_m2", float(m_s.group(2)), op,
                               unit_raw="m²", evidence=m_s.group(0), confidence=0.94)

    # ---- 4) 起飞总重 MTOW vs 有效载荷 payload_kg
    for clause in pos_clauses:
        m_mtow = re.search(
            r"(?:最大起飞重量|起飞重量|起飞总重|起飞质量|整机重量|全重|总重|MTOW)\s*(" + _OP_PRE + r")"
            + _NUM + r"\s*(kg|公斤|千克|g|克|t|吨|斤|lb|磅)?",
            clause, re.I,
        )
        if m_mtow:
            m_kg, u_raw = _mass_to_kg(float(m_mtow.group(2)), m_mtow.group(3))
            op = _detect_op(m_mtow.group(1) or "", clause[m_mtow.end():m_mtow.end() + 8])
            _merge_bound_or_eq(constraints, "mtow_kg", m_kg, op,
                               unit_raw=u_raw, evidence=m_mtow.group(0), confidence=0.96)
        m_pl = re.search(
            r"(?:任务载荷|有效载荷|载荷|载重|payload)\s*(" + _OP_PRE + r")"
            + _NUM + r"\s*(kg|公斤|千克|g|克|t|吨|斤|lb|磅)?",
            clause, re.I,
        )
        if m_pl:
            p_kg, u_raw = _mass_to_kg(float(m_pl.group(2)), m_pl.group(3))
            op = _detect_op(m_pl.group(1) or "", clause[m_pl.end():m_pl.end() + 8])
            _merge_bound_or_eq(constraints, "payload_kg", p_kg, op,
                               unit_raw=u_raw, evidence=m_pl.group(0), confidence=0.96)

    # ---- 5) 失速速度 & 巡航速度（区分高度干扰，支持速度后置与 km/h / 节）
    for clause in pos_clauses:
        m_vs = re.search(
            r"(?:失速速度|最小平飞速度|进近速度|Vs)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _SPD_U + r"?",
            clause, re.I,
        )
        if m_vs:
            vs_ms, u_raw = _speed_to_ms(float(m_vs.group(2)), m_vs.group(3), altitude_m=alt_cur)
            op = _detect_op(m_vs.group(1) or "", clause[m_vs.end():m_vs.end() + 8])
            if op == "eq":
                op = "le"
            _merge_bound_or_eq(constraints, "stall_speed_ms", vs_ms, op,
                               unit_raw=u_raw, evidence=m_vs.group(0), confidence=0.96)

        # 巡航速度：显式“巡航速度/飞行速度/速度”，或“以 X km/h 巡航”，避免匹配“巡航高度”与“失速速度”
        clause_no_vs = re.sub(r"(?:失速速度|最小平飞速度|进近速度|Vs)\s*" + _OP_PRE + _NUM + r"\s*" + _SPD_U + r"?", "", clause, flags=re.I)
        clause_no_alt = re.sub(
            r"(?:(?:巡航高度|飞行高度|海拔)\s*" + _OP_PRE + _NUM + r"\s*" + _ALT_U + r"?|"
            + _NUM + r"\s*" + _ALT_U + r"\s*(?:巡航高度|飞行高度|海拔))",
            " ", clause_no_vs, flags=re.I,
        )
        for pat in (
            r"(?:巡航速度|巡航空速|飞行速度|巡航|速度|空速)\s*(?!高度)(" + _OP_PRE + r")" + _NUM + r"\s*" + _SPD_U + r"?",
            r"(?:以|按|在)\s*(" + _OP_PRE + r")" + _NUM + r"\s*" + _SPD_U + r"\s*(?:巡航|飞行)",
            r"()" + _NUM + r"\s*(km/h|kph|kmh|公里/小时|公里每小时|kt|kts|节|m/s|米/秒)\s*(?:巡航|飞行)",
        ):
            m_vc = re.search(pat, clause_no_alt, re.I)
            if m_vc:
                vc_ms, u_raw = _speed_to_ms(float(m_vc.group(2)), m_vc.group(3), altitude_m=alt_cur)
                op = _detect_op(m_vc.group(1) or "", clause_no_alt[m_vc.end():m_vc.end() + 8])
                _merge_bound_or_eq(constraints, "cruise_speed_ms", vc_ms, op,
                                   unit_raw=u_raw, evidence=m_vc.group(0), confidence=0.95)
                break

    # ---- 6) 续航 / 航程
    for clause in pos_clauses:
        m_end = re.search(
            r"(?:续航时间?|航时|留空时间?|滞空时间?|endurance)\s*(" + _OP_PRE + r")"
            + _NUM + r"\s*(小时|h|hr|hrs|分钟|分|min|mins)?",
            clause, re.I,
        )
        if m_end:
            eh, u_raw = _time_to_h(float(m_end.group(2)), m_end.group(3))
            op = _detect_op(m_end.group(1) or "", clause[m_end.end():m_end.end() + 8])
            if op == "eq":
                op = "ge"
            _merge_bound_or_eq(constraints, "endurance_h", eh, op,
                               unit_raw=u_raw, evidence=m_end.group(0), confidence=0.94)
        m_rng = re.search(
            r"(?:航程|飞行距离|作业半径|range)\s*(" + _OP_PRE + r")"
            + _NUM + r"\s*(km|公里|千米|m|米)?",
            clause, re.I,
        )
        if m_rng:
            r_val = float(m_rng.group(2))
            u = (m_rng.group(3) or "km").lower()
            r_km = r_val / 1000.0 if u in ("m", "米") else r_val
            op = _detect_op(m_rng.group(1) or "", clause[m_rng.end():m_rng.end() + 8])
            if op == "eq":
                op = "ge"
            _merge_bound_or_eq(constraints, "range_km", r_km, op,
                               unit_raw="km", evidence=m_rng.group(0), confidence=0.94)

    # ---- 7) 静稳裕度 / 重心 / 尾容量 / 推进效率
    for clause in pos_clauses:
        m_sm = re.search(
            r"(?:静稳定裕度|静稳定|稳定裕度|SM)\s*(" + _OP_PRE + r")" + _NUM_SIGNED + r"\s*%",
            clause, re.I,
        )
        if m_sm:
            _merge_bound_or_eq(constraints, "static_margin_percent", float(m_sm.group(2)), "eq",
                               unit_raw="%MAC", evidence=m_sm.group(0), confidence=0.96)
        m_cg = re.search(
            r"(?:重心|CG)\s*(?:位置|位于|在|:|为|约)?\s*" + _NUM + r"\s*%",
            clause, re.I,
        )
        if m_cg:
            _merge_bound_or_eq(constraints, "cg_percent_mac", float(m_cg.group(1)), "eq",
                               unit_raw="%MAC", evidence=m_cg.group(0), confidence=0.95)
        m_tv = re.search(r"(?:尾容量|尾容积|Vh)\s*[为约达:=]?\s*" + _NUM, clause, re.I)
        if m_tv:
            _merge_bound_or_eq(constraints, "tail_volume", float(m_tv.group(1)), "eq",
                               unit_raw="Vh", evidence=m_tv.group(0), confidence=0.94)
        m_eta = re.search(r"(?:推进效率|螺旋桨效率|动力效率)\s*[为约:=]?\s*" + _NUM + r"\s*(%)?", clause, re.I)
        if m_eta:
            ev = float(m_eta.group(1))
            if m_eta.group(2) == "%" or ev > 1.0:
                ev /= 100.0
            _merge_bound_or_eq(constraints, "prop_efficiency", ev, "eq",
                               unit_raw="η", evidence=m_eta.group(0), confidence=0.92)

    # ---- 8) 翼型
    for pat, af_key in AIRCRAFT_AIRFOIL_PATTERNS:
        m_af = re.search(pat, pos_text, re.I)
        if m_af:
            constraints["airfoil"] = _item(af_key, op="eq", evidence=m_af.group(0), confidence=0.96)
            break

    # ---- 9) 操纵舵面 & 部件显式开关
    if re.search(r"全舵面|三轴舵面|完整舵面", pos_text):
        controls.update({"aileron": True, "elevator": True, "rudder": True})
    if re.search(r"副翼|aileron", pos_text, re.I):
        controls["aileron"] = True
    if re.search(r"升降舵|elevator", pos_text, re.I):
        controls["elevator"] = True
    if re.search(r"方向舵|rudder", pos_text, re.I):
        controls["rudder"] = True
    # 否定舵面
    neg_joined = "，".join(neg_clauses)
    if re.search(r"无机身|去机身|不含机身", text) or "机身" in neg_joined:
        components["fuselage"] = False
    if re.search(r"无垂尾|去垂尾|不含垂尾", text) or "垂尾" in neg_joined:
        components["vtail"] = False
    if re.search(r"无平尾|去平尾|不含平尾", text) or "平尾" in neg_joined:
        components["htail"] = False

    # ---- 10) 外形细节（只填入用户显式提及的字段，绝不覆写构型预设！）
    for clause in pos_clauses:
        # V 尾上反角（优先识别，以免被主翼上反角误捕）
        m_vtail = re.search(r"(?:V\s*尾|V型尾翼|平尾)\s*(?:上反角?|夹角|角度)?\s*[为约:=]?\s*" + _NUM_SIGNED + r"\s*(?:度|°)?", clause, re.I)
        if m_vtail:
            shape["htail_dihedral_deg"] = float(m_vtail.group(1))
            if re.search(r"V\s*尾|V型尾翼", clause, re.I):
                components.setdefault("htail", True)
                components.setdefault("vtail", False)
        elif re.search(r"V\s*尾|V型尾翼", clause, re.I):
            shape["htail_dihedral_deg"] = 35.0
            components.setdefault("htail", True)
            components.setdefault("vtail", False)

        # 主翼后掠角
        m_sw = re.search(r"(?:主翼)?后掠角?\s*[为约:=]?\s*" + _NUM_SIGNED + r"\s*(?:度|°)?", clause)
        if m_sw and "垂尾" not in clause[:m_sw.start()][-6:]:
            shape["sweep_deg"] = float(m_sw.group(1))
        # 主翼上反角（排除 V尾/平尾上反）
        clause_no_vtail = re.sub(r"(?:V\s*尾|V型尾翼|平尾)\s*(?:上反角?|夹角)?\s*[为约:=]?\s*" + _NUM_SIGNED + r"\s*(?:度|°)?", "", clause, flags=re.I)
        m_dh = re.search(r"(?:主翼)?上反角?\s*[为约:=]?\s*" + _NUM_SIGNED + r"\s*(?:度|°)?", clause_no_vtail)
        if m_dh:
            shape["dihedral_deg"] = float(m_dh.group(1))
        # 梢根比
        m_tp = re.search(r"梢根比\s*[为约:=]?\s*" + _NUM, clause)
        if m_tp:
            shape["taper_ratio"] = float(m_tp.group(1))
        # 扭转角
        m_tw = re.search(r"扭转角?\s*[为约:=]?\s*" + _NUM_SIGNED + r"\s*(?:度|°)?", clause)
        if m_tw:
            shape["twist_deg"] = float(m_tw.group(1))
        # 相对厚度
        m_th = re.search(r"(?:相对厚度|厚度比)\s*[为约:=]?\s*" + _NUM + r"\s*(%)?", clause)
        if m_th:
            tv = float(m_th.group(1))
            shape["thickness_ratio"] = tv / 100.0 if (m_th.group(2) == "%" or tv > 1.0) else tv
        # 翼尖小翼
        m_wl = re.search(r"(?:翼尖小翼|小翼)(?:高度)?\s*[为约:=]?\s*" + _NUM + r"\s*" + _LEN_U + r"?", clause, re.I)
        if m_wl:
            wl_m, _ = _length_to_m(float(m_wl.group(1)), m_wl.group(2), default_unit="m")
            shape["winglet_height_m"] = wl_m
        elif re.search(r"带翼尖小翼|加装?小翼|有小翼", clause):
            shape.setdefault("winglet_height_m", 0.18)
        # 机身长/径、尾力臂
        m_fl = re.search(r"机身长(?:度)?\s*[为约:=]?\s*" + _NUM + r"\s*" + _LEN_U + r"?", clause, re.I)
        if m_fl:
            shape["fuselage_length_m"], _ = _length_to_m(float(m_fl.group(1)), m_fl.group(2), default_unit="m")
        m_fd = re.search(r"机身直?径\s*[为约:=]?\s*" + _NUM + r"\s*" + _LEN_U + r"?", clause, re.I)
        if m_fd:
            shape["fuselage_diameter_m"], _ = _length_to_m(float(m_fd.group(1)), m_fd.group(2), default_unit="m")
        m_ta = re.search(r"尾力臂\s*[为约:=]?\s*" + _NUM + r"\s*" + _LEN_U + r"?", clause, re.I)
        if m_ta:
            shape["tail_arm_m"], _ = _length_to_m(float(m_ta.group(1)), m_ta.group(2), default_unit="m")

    # ---- 11) 优化目标
    opt_obj = None
    if re.search(r"升阻比(?:尽量)?高|最大升阻比|高升阻比|气动效率高|优化.*升阻比", pos_text):
        opt_obj = "max_ld"
    elif re.search(r"最小功率|功耗最低|功率尽量低|最省电|低功耗", pos_text):
        opt_obj = "min_power"
    elif re.search(r"最大航程|远航程|长航程|长航时|续航尽量长", pos_text):
        opt_obj = "max_range"
    if opt_obj:
        constraints["optimize_objective"] = _item(opt_obj, op="target_max", evidence=opt_obj, confidence=0.92)

    # ---- 12) 物理冲突校验
    vc = (constraints.get("cruise_speed_ms") or {}).get("value")
    vs = (constraints.get("stall_speed_ms") or {}).get("value")
    if vc is not None and vs is not None and float(vs) >= float(vc) * 0.92:
        conflicts.append({
            "code": "stall_near_cruise",
            "severity": "error",
            "message": f"失速速度约束 {vs:.1f} m/s 过于接近或高于巡航速度 {vc:.1f} m/s（建议 Vs ≤ 0.7×Vcruise）",
        })
        clarifying.append("失速速度上限与巡航速度过近，请确认是否需要调高巡航速度或调低失速上限？")
    pl_v = (constraints.get("payload_kg") or {}).get("value")
    mt_v = (constraints.get("mtow_kg") or {}).get("value")
    if pl_v is not None and mt_v is not None and float(pl_v) >= float(mt_v):
        conflicts.append({
            "code": "payload_exceeds_mtow",
            "severity": "error",
            "message": f"有效载荷 {pl_v:g} kg ≥ 最大起飞重量 {mt_v:g} kg，物理不可行",
        })

    # ---- 13) 意图分类
    is_modify = bool(previous_design) and bool(
        re.search(r"改[成为到小大高低]|调整|调[小大高低]|降[低到]?|提高|增加|减少|换成|加上|去掉|再试|基于上", text)
    )
    if comparison.get("enabled"):
        intent = "compare"
    elif is_modify:
        intent = "modify"
    elif opt_obj:
        intent = "optimize"
    elif ("span_m" not in constraints or "chord_m" not in constraints) and (
        "payload_kg" in constraints or "mtow_kg" in constraints or "cruise_speed_ms" in constraints
        or "endurance_h" in constraints or "range_km" in constraints or "stall_speed_ms" in constraints
    ):
        intent = "mission_sizing"
    else:
        intent = "forward"

    if not constraints and not previous_design:
        clarifying.append("未识别到明确总体参数或任务指标，建议提供「载荷/起飞重量、巡航速度、失速速度/续航」或「翼展、弦长」。")

    return {
        "domain": "aircraft",
        "prompt": text,
        "intent": intent,
        "constraints": constraints,
        "shape": shape,
        "components": components,
        "controls": controls,
        "comparison": comparison,
        "assumptions": assumptions,
        "conflicts": conflicts,
        "clarifying_questions": clarifying,
        "negated_clauses": neg_clauses,
        "llm_enhanced": False,
    }


# ===================================================================== LLM 结构化增强（可选）
_LLM_EXTRACT_PROMPTS = {
    "propeller": (
        "你是航空螺旋桨气动工况解析专家。请将用户的中文/英文自然语言需求严格解析为 JSON 对象，仅输出合法 JSON，禁止多余文字。\n"
        "所有数值必须换算为国际单位制(SI)：长度用 m、速度用 m/s、推力用 N(1 kgf=9.80665 N)、功率用 W(1 kW=1000 W)、转速用 rpm、海拔用 m。\n"
        "JSON Schema:\n"
        "{\n"
        '  "intent": "forward|inverse|optimize|compare|modify",\n'
        '  "constraints": {\n'
        '    "diameter_m": {"value": number, "op": "eq|le|ge|range", "min": null|number, "max": null|number},\n'
        '    "blade_count": {"value": int, "op": "eq"},\n'
        '    "pitch_m": {"value": number, "op": "eq|le|ge"},\n'
        '    "rpm": {"value": number, "op": "eq|le|ge", "max": null|number},\n'
        '    "altitude_m": {"value": number, "op": "eq"},\n'
        '    "vinf_ms": {"value": number, "op": "eq"},\n'
        '    "target_thrust_n": {"value": number, "op": "eq|ge|le"},\n'
        '    "target_power_w": {"value": number, "op": "eq|le"},\n'
        '    "tip_mach": {"value": number, "op": "le"},\n'
        '    "rotor_config": {"value": "single|coaxial", "op": "eq"},\n'
        '    "coaxial_spacing_m": {"value": number, "op": "eq"},\n'
        '    "prop_type": {"value": "electric|fuel|helicopter", "op": "eq"},\n'
        '    "airfoil": {"value": string, "op": "eq"},\n'
        '    "optimize_objective": {"value": "max_fom|min_power_at_thrust|max_thrust_at_power|low_noise", "op": "target_max"}\n'
        "  },\n"
        '  "shape": {"sweep_root": number, "sweep_tip": number, "chord_tip": number, "twist_root": number, "twist_tip": number},\n'
        '  "comparison": {"enabled": bool, "axis": string, "values": []},\n'
        '  "clarifying_questions": [string]\n'
        "}\n"
        "只填写用户明确提及或合理推导的字段，未提及的字段不要放入 constraints；注意识别否定语（如“不要用2叶”）不要错抽被否定值。"
        "有 previous_design 时仅返回本轮点名修改的字段，不要复述基线或推导其他改动。"
    ),
    "aircraft": (
        "你是固定翼飞行器总体设计工况解析专家。请将用户自然语言需求严格解析为 JSON 对象，仅输出合法 JSON。\n"
        "所有数值必须换算为 SI 单位：长度用 m、速度用 m/s(km/h÷3.6, 节×0.5144)、质量用 kg(g÷1000)、海拔用 m(km×1000)、航时用 h、航程用 km。\n"
        "JSON Schema:\n"
        "{\n"
        '  "intent": "forward|mission_sizing|optimize|compare|modify",\n'
        '  "constraints": {\n'
        '    "config": {"value": "conventional|flying_wing|tandem|canard", "op": "eq"},\n'
        '    "span_m": {"value": number, "op": "eq|le|ge", "max": null|number},\n'
        '    "chord_m": {"value": number, "op": "eq|le|ge"},\n'
        '    "aspect_ratio": {"value": number, "op": "eq|ge|le"},\n'
        '    "payload_kg": {"value": number, "op": "eq"},\n'
        '    "mtow_kg": {"value": number, "op": "eq|le"},\n'
        '    "cruise_speed_ms": {"value": number, "op": "eq"},\n'
        '    "stall_speed_ms": {"value": number, "op": "le"},\n'
        '    "endurance_h": {"value": number, "op": "ge"},\n'
        '    "range_km": {"value": number, "op": "ge"},\n'
        '    "altitude_m": {"value": number, "op": "eq"},\n'
        '    "static_margin_percent": {"value": number, "op": "eq"},\n'
        '    "cg_percent_mac": {"value": number, "op": "eq"},\n'
        '    "tail_volume": {"value": number, "op": "eq"},\n'
        '    "airfoil": {"value": string, "op": "eq"},\n'
        '    "optimize_objective": {"value": "max_ld|min_power|max_range", "op": "target_max"}\n'
        "  },\n"
        '  "components": {"fuselage": bool, "wing1": bool, "wing2": bool, "htail": bool, "vtail": bool},\n'
        '  "controls": {"aileron": bool, "elevator": bool, "rudder": bool},\n'
        '  "shape": {"sweep_deg": number, "dihedral_deg": number, "winglet_height_m": number, "htail_dihedral_deg": number, "taper_ratio": number},\n'
        '  "comparison": {"enabled": bool, "axis": string, "values": []},\n'
        '  "clarifying_questions": [string]\n'
        "}\n"
        "只填写用户明确提及或合理推导的字段，未提及的字段不要编造；注意否定语（如“不要飞翼”）不要误选被否定构型。"
    ),
}


def _extract_json_block(text: str) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if m:
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except Exception:  # noqa: BLE001
            pass
    return None


_PROP_RANGES = {
    "diameter_m": (0.03, 3.0), "blade_count": (2, 12), "pitch_m": (0.01, 2.0),
    "rpm": (100, 35000), "altitude_m": (-500, 11000), "vinf_ms": (0, 120),
    "coaxial_spacing_m": (0.01, 2.0), "tip_mach": (0.05, 0.99),
    "target_thrust_n": (0, 1e7), "target_power_w": (0, 1e9),
}
_PROP_CHOICES = {
    "prop_type": ("electric", "fuel", "helicopter"),
    "rotor_config": ("single", "coaxial"),
    "airfoil": airfoils.AIRFOILS,
    "optimize_objective": ("max_fom", "min_power_at_thrust", "max_thrust_at_power", "low_noise"),
}
_MODIFY_CUES = {
    "diameter_m": r"直径|桨径|外径|diameter", "blade_count": r"叶数|叶片数|几叶|blades?",
    "pitch_m": r"桨距|螺距|pitch", "rpm": r"转速|rpm|每分",
    "altitude_m": r"海拔|高度|altitude", "vinf_ms": r"来流|速度|巡航|前飞|空速|vinf|speed",
    "target_thrust_n": r"推力|拉力|thrust", "target_power_w": r"功率|power",
    "coaxial_spacing_m": r"间距|spacing", "rotor_config": r"构型|同轴|共轴|单桨|coaxial",
    "prop_type": r"桨型|电动|油动|直升机|燃油|尾桨", "airfoil": r"翼型|airfoil|naca",
}


def _finite_number(value: Any) -> bool:
    return type(value) in (int, float) and abs(value) < math.inf


def _validate_prop_extraction(parsed: dict[str, Any]) -> None:
    constraints = parsed.get("constraints", {})
    shape = parsed.get("shape", {})
    if not isinstance(constraints, dict) or not isinstance(shape, dict) or not (constraints or shape):
        raise ValueError
    for key, item in constraints.items():
        if not isinstance(item, dict):
            raise ValueError
        value, op = item.get("value"), item.get("op", "eq")
        lo, hi = item.get("min"), item.get("max")
        if key in _PROP_CHOICES:
            if value not in _PROP_CHOICES[key] or lo is not None or hi is not None:
                raise ValueError
            if op != "eq" and not (key == "optimize_objective" and op == "target_max"):
                raise ValueError
            continue
        if key not in _PROP_RANGES or op not in ("eq", "le", "ge", "range"):
            raise ValueError
        lower, upper = _PROP_RANGES[key]
        for number in (value, lower if lo is None else lo, upper if hi is None else hi):
            if not _finite_number(number) or not lower <= number <= upper:
                raise ValueError
        if (key == "blade_count" and int(value) != value) or (key.startswith("target_") and value <= 0):
            raise ValueError
        if op == "range" and (lo is None or hi is None):
            raise ValueError
        if (lo is not None and lo > value) or (hi is not None and hi < value):
            raise ValueError
    if any(k not in ShapeOptions.__dataclass_fields__ or not _finite_number(v) for k, v in shape.items()):
        raise ValueError
    checked_shape = ShapeOptions(**shape).model_dump()
    if any(checked_shape[k] != v for k, v in shape.items()):
        raise ValueError


def _unsupported_response_format(exc: Exception) -> bool:
    if isinstance(exc, TypeError):
        return bool(re.search(r"unexpected keyword argument ['\"]response_format['\"]", str(exc)))
    if getattr(exc, "status_code", None) not in (400, 422):
        return False
    detail = f"{exc} {getattr(exc, 'body', '')}".lower()
    return "response_format" in detail and bool(re.search(
        r"unsupported|not supported|does not support|unknown (?:field|parameter|argument)|"
        r"unrecognized|not permitted|extra_forbidden|not allowed|不支持|未知参数|不允许", detail
    ))


def _refine_with_llm(base_ir: dict[str, Any], llm_config: dict[str, Any],
                     previous_design: dict[str, Any] | None = None,
                     timeout: float = 25.0, provider_chat: Any = None) -> dict[str, Any]:
    """用 LLM Structured Output 补全确定性解析器未识别的隐式/口语化语义，同时保留高置信度 SI 符号抽取。"""
    from .. import providers as _providers

    base_url = str(llm_config.get("base_url") or llm_config.get("endpoint") or "").strip()
    api_key = str(llm_config.get("api_key") or "").strip()
    model = str(llm_config.get("model") or "").strip()
    domain = base_ir["domain"]
    if domain == "propeller":
        from ..studio_support import extract_json_object, is_loopback_url

        if not (base_url and model and (api_key or is_loopback_url(base_url))):
            return {**base_ir, "llm_error": "螺旋桨模型配置不完整，请检查端点、模型及密钥。"}
    elif not (base_url and api_key and model):
        return base_ir
    sys_prompt = _LLM_EXTRACT_PROMPTS[domain]
    user_payload: dict[str, Any] = {
        "user_prompt": base_ir["prompt"].partition("【上传技术文档解析内容】")[0].strip(),
        "deterministic_pre_extraction": {
            k: {"value": v.get("value"), "op": v.get("op")}
            for k, v in (base_ir.get("constraints") or {}).items()
        },
    }
    if previous_design:
        user_payload["previous_design"] = previous_design
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]
    chat = provider_chat if provider_chat is not None else _providers.chat
    kwargs = dict(base_url=base_url, api_key=api_key, model=model, messages=messages,
                  tools=None, temperature=0.1, timeout=timeout)
    # Kimi Coding can return a malformed constraint object in forced JSON mode.
    # Keep the same JSON prompt and schema validation as the compatibility path.
    plain_json = domain == "propeller" and base_url.rstrip("/") == "https://api.kimi.com/coding/v1"
    try:
        resp = chat(**kwargs) if plain_json else chat(**kwargs, response_format={"type": "json_object"})
    except Exception as exc:
        if plain_json or (domain == "propeller" and not _unsupported_response_format(exc)):
            return {**base_ir, "llm_error": "螺旋桨模型接口调用失败。"}
        try:
            resp = chat(**kwargs)
        except Exception:  # noqa: BLE001
            if domain == "propeller":
                return {**base_ir, "llm_error": "螺旋桨模型兼容请求失败。"}
            return base_ir

    if domain == "propeller":
        try:
            content = resp["content"]
            if not isinstance(content, str) or content.lstrip().startswith("["):
                raise ValueError
            parsed = extract_json_object(content)
            _validate_prop_extraction(parsed)
        except Exception:
            return {**base_ir, "llm_error": "螺旋桨模型输出无效，请检查 JSON 结构、字段与数值范围。"}
    else:
        parsed = _extract_json_block(resp.get("content", ""))
        if not parsed:
            return base_ir

    merged = dict(base_ir)
    merged["constraints"] = dict(base_ir["constraints"])
    merged["shape"] = dict(base_ir.get("shape") or {})
    merged["llm_enhanced"] = True
    adopted: list[str] = []
    modifying = domain == "propeller" and bool(previous_design)
    change_text = "，".join(_prop_clauses(base_ir["prompt"], True)[0]) if modifying else ""

    llm_constraints = parsed.get("constraints")
    if isinstance(llm_constraints, dict):
        for key, raw_item in llm_constraints.items():
            if not isinstance(raw_item, dict) or raw_item.get("value") is None:
                continue
            val = raw_item.get("value")
            if isinstance(val, bool) or val == "":
                continue
            # 高置信度确定性显式解析优先（防 LLM 算术换算误差），仅在缺失或低置信度推导时用 LLM 补齐
            existing = merged["constraints"].get(key)
            if existing is None or existing.get("source") in ("assumed",):
                if modifying and (key not in _MODIFY_CUES or not re.search(_MODIFY_CUES[key], change_text, re.I)):
                    continue
                op = str(raw_item.get("op") or "eq")
                vmin = raw_item.get("min")
                vmax = raw_item.get("max")
                merged["constraints"][key] = _item(
                    val, op=op, source="llm", unit_raw="SI(LLM)",
                    evidence="LLM语义抽取", confidence=0.88,
                    vmin=float(vmin) if _finite_number(vmin) else None,
                    vmax=float(vmax) if _finite_number(vmax) else None,
                )
                adopted.append(key)

    for sh_k, sh_v in (parsed.get("shape") or {}).items():
        if modifying and sh_k not in change_text:
            continue
        if _finite_number(sh_v) and sh_k not in merged["shape"]:
            merged["shape"][sh_k] = float(sh_v)
            adopted.append(f"shape.{sh_k}")

    if domain == "propeller":
        merged["llm_fields"] = adopted
        if modifying and not adopted and not merged["constraints"] and not merged["shape"]:
            return {**base_ir, "llm_error": "螺旋桨模型没有返回本轮指定的修改字段。"}
        if adopted and not base_ir["constraints"] and not modifying:
            merged["clarifying_questions"] = [q for q in merged["clarifying_questions"]
                                              if not q.startswith("未识别到明确几何")]
        if not modifying and merged["intent"] == "forward":
            if "optimize_objective" in adopted:
                merged["intent"] = "optimize"
            elif any(k in adopted for k in ("target_thrust_n", "target_power_w")):
                merged["intent"] = "inverse"

    if domain == "aircraft":
        merged["components"] = dict(base_ir.get("components") or {})
        for ck, cv in (parsed.get("components") or {}).items():
            if isinstance(cv, bool) and ck not in merged["components"]:
                merged["components"][ck] = cv
        merged["controls"] = dict(base_ir.get("controls") or {})
        for ck, cv in (parsed.get("controls") or {}).items():
            if isinstance(cv, bool) and ck not in merged["controls"]:
                merged["controls"][ck] = cv

    llm_cmp = parsed.get("comparison")
    if isinstance(llm_cmp, dict) and llm_cmp.get("enabled") and not (merged.get("comparison") or {}).get("enabled"):
        vals = llm_cmp.get("values")
        if isinstance(vals, list) and len(vals) >= 2 and llm_cmp.get("axis"):
            merged["comparison"] = {
                "enabled": True,
                "axis": str(llm_cmp["axis"]),
                "values": vals[:4],
                "label": " vs ".join(str(x) for x in vals[:4]),
            }
            merged["intent"] = "compare"

    llm_qs = parsed.get("clarifying_questions")
    if isinstance(llm_qs, list):
        qs = list(merged.get("clarifying_questions") or [])
        for q in llm_qs[:2]:
            qs_s = str(q).strip()
            if qs_s and qs_s not in qs:
                qs.append(qs_s)
        merged["clarifying_questions"] = qs

    return merged


# ===================================================================== 对外公开入口
def parse_propeller_nl(prompt: str, *, llm_config: dict[str, Any] | None = None,
                       use_llm: bool = False,
                       previous_design: dict[str, Any] | None = None,
                       timeout: float = 25.0, provider_chat: Any = None) -> dict[str, Any]:
    """解析螺旋桨自然语言工况，返回结构化 Constraint IR。"""
    ir = _parse_propeller_deterministic(prompt, previous_design=previous_design)
    if use_llm:
        ir = _refine_with_llm(ir, llm_config or {}, previous_design=previous_design,
                              timeout=timeout, provider_chat=provider_chat)
    return ir


def parse_aircraft_nl(prompt: str, *, llm_config: dict[str, Any] | None = None,
                      use_llm: bool = False,
                      previous_design: dict[str, Any] | None = None,
                      timeout: float = 25.0) -> dict[str, Any]:
    """解析飞行器自然语言工况，返回结构化 Constraint IR。"""
    ir = _parse_aircraft_deterministic(prompt, previous_design=previous_design)
    if use_llm and llm_config and llm_config.get("api_key"):
        ir = _refine_with_llm(ir, llm_config, previous_design=previous_design, timeout=timeout)
    return ir


def summarize_ir_chips(ir: dict[str, Any]) -> list[dict[str, Any]]:
    """把 Constraint IR 转为前端「解析工况确认卡」的标签数组。"""
    labels = {
        "diameter_m": ("直径", "m"),
        "blade_count": ("叶片数", "叶"),
        "pitch_m": ("桨距", "m"),
        "rpm": ("转速", "rpm"),
        "altitude_m": ("海拔", "m"),
        "vinf_ms": ("来流/巡航速度", "m/s"),
        "target_thrust_n": ("目标推力", "N"),
        "target_power_w": ("功率", "W"),
        "tip_mach": ("叶尖马赫数", "Ma"),
        "rotor_config": ("旋翼构型", ""),
        "coaxial_spacing_m": ("共轴间距", "m"),
        "prop_type": ("桨型", ""),
        "airfoil": ("翼型", ""),
        "optimize_objective": ("优化目标", ""),
        "config": ("构型布局", ""),
        "span_m": ("翼展", "m"),
        "chord_m": ("平均弦长", "m"),
        "aspect_ratio": ("展弦比", ""),
        "wing_area_m2": ("翼面积", "m²"),
        "payload_kg": ("有效载荷", "kg"),
        "mtow_kg": ("起飞总重", "kg"),
        "cruise_speed_ms": ("巡航速度", "m/s"),
        "stall_speed_ms": ("失速速度", "m/s"),
        "endurance_h": ("续航时间", "h"),
        "range_km": ("航程", "km"),
        "static_margin_percent": ("静稳定裕度", "%MAC"),
        "cg_percent_mac": ("重心位置", "%MAC"),
        "tail_volume": ("尾容量 Vh", ""),
        "prop_efficiency": ("推进效率", ""),
    }
    op_sym = {"eq": "=", "le": "≤", "ge": "≥", "range": "∈", "target_max": "优化:", "target_min": "优化:"}
    chips: list[dict[str, Any]] = []
    for k, item in (ir.get("constraints") or {}).items():
        name, unit = labels.get(k, (k, ""))
        op = str(item.get("op") or "eq")
        val = item.get("value")
        if op == "range" and item.get("min") is not None and item.get("max") is not None:
            val_str = f"[{item['min']:g}, {item['max']:g}] {unit}".strip()
        elif isinstance(val, float):
            val_str = f"{val:.4g} {unit}".strip()
        else:
            val_str = f"{val} {unit}".strip()
        extra_bounds = []
        if op == "eq" and item.get("max") is not None:
            extra_bounds.append(f"≤{item['max']:g}")
        if op == "eq" and item.get("min") is not None:
            extra_bounds.append(f"≥{item['min']:g}")
        if extra_bounds:
            val_str += f" ({', '.join(extra_bounds)})"
        chips.append({
            "key": k,
            "label": name,
            "op": op,
            "op_symbol": op_sym.get(op, "="),
            "value": val,
            "display": f"{name} {op_sym.get(op, '=')} {val_str}",
            "source": item.get("source", "explicit"),
            "evidence": item.get("evidence", ""),
        })
    return chips


__all__ = [
    "parse_propeller_nl",
    "parse_aircraft_nl",
    "summarize_ir_chips",
]
