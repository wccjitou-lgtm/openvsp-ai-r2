"""中文 Word 设计报告生成（python-docx）。

模板约定
--------
内置模板 ``templates/design_report_template.docx`` 中以 ``{%TITLE%}`` 形式
的段落作为占位符；生成时在占位段落位置插入文本 / 表格 / 图片，然后删除占位

    {%TITLE%}        报告标题（封面）
    {%SUBTITLE%}     副标题
    {%META%}         封面信息（多行）
    {%REQUIREMENTS%} 设计任务与要求（文字 + 表格）
    {%PARAMS%}       几何参数（表格）
    {%ANALYSIS_SETUP%} VSPAERO 计算设置（表格）
    {%RESULTS%}      气动结果（表格 + 图）
    {%STABILITY%}    稳定性结果（表格）
    {%OPTIMIZATION%} 优化与迭代（表格）
    {%CONCLUSIONS%}  结论与建议（文字条目）
    {%FILES%}        输出文件清单（表格）
    {%LIMITATIONS%}  已知限制（文字条目）

若模板缺失，则按同样样式从头生成文档（降级路径）。
"""

from __future__ import annotations

import math
import os
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph

#: 占位符 → 内容块 的映射在填充时使用；以下为模板必需占位符
REQUIRED_PLACEHOLDERS = (
    "{%TITLE%}", "{%SUBTITLE%}", "{%META%}", "{%REQUIREMENTS%}",
    "{%PARAMS%}", "{%ANALYSIS_SETUP%}", "{%RESULTS%}", "{%STABILITY%}",
    "{%OPTIMIZATION%}", "{%CONCLUSIONS%}", "{%FILES%}", "{%LIMITATIONS%}",
)

SONG = "宋体"
HEI = "黑体"
TNR = "Times New Roman"


# --------------------------------------------------------------------------- #
# 字体 / 表格样式辅助
# --------------------------------------------------------------------------- #
def set_font(run, size: float = 10.5, east: str = SONG,
             ascii_font: str = TNR, bold: bool = False,
             color: tuple[int, int, int] | None = None) -> None:
    """设置中英文字体（python-docx 需要显式写 w:eastAsia）。"""
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.name = ascii_font
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), east)
    rfonts.set(qn("w:ascii"), ascii_font)
    rfonts.set(qn("w:hAnsi"), ascii_font)
    if color:
        run.font.color.rgb = RGBColor(*color)


def _shade_cell(cell, fill: str = "E7E9EC") -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _set_cell_text(cell, text: object, size: float = 9.0, bold: bool = False,
                   align=WD_ALIGN_PARAGRAPH.CENTER, east: str = SONG) -> None:
    cell.text = ""
    paragraph = cell.paragraphs[0]
    paragraph.alignment = align
    paragraph.paragraph_format.space_before = Pt(1)
    paragraph.paragraph_format.space_after = Pt(1)
    set_font(paragraph.add_run(str(text)), size=size, east=east, bold=bold)


def add_table_block(doc: Document, paragraph: Paragraph,
                    headers: Iterable[object], rows: Iterable[Iterable[object]],
                    widths: list[float] | None = None,
                    font_size: float = 9.0) -> None:
    """在占位段落之前插入表格（Table Grid 样式、表头加粗 + 底纹）。"""
    headers = [str(item) for item in headers]
    rows = [[("" if value is None else value) for value in row] for row in rows]
    table = doc.add_table(rows=1, cols=len(headers))
    try:
        table.style = doc.styles["Table Grid"]
    except KeyError:
        table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for index, header in enumerate(headers):
        cell = table.rows[0].cells[index]
        _set_cell_text(cell, header, size=font_size, bold=True, east=HEI)
        _shade_cell(cell)
    for row in rows:
        cells = table.add_row().cells
        for index, value in enumerate(row[:len(cells)]):
            _set_cell_text(cells[index], value, size=font_size)
    if widths:
        for row in table.rows:
            for index, width in enumerate(widths):
                if index < len(row.cells):
                    row.cells[index].width = Cm(width)
    paragraph._p.addprevious(table._tbl)


def insert_paragraph_before(doc: Document, paragraph: Paragraph, text: str = "",
                            size: float = 10.5, bold: bool = False,
                            east: str = SONG, style: str | None = None,
                            align=WD_ALIGN_PARAGRAPH.JUSTIFY,
                            first_line_indent: bool = True) -> Paragraph:
    new_p = OxmlElement("w:p")
    paragraph._p.addprevious(new_p)
    created = Paragraph(new_p, paragraph._parent)
    if style:
        try:
            created.style = doc.styles[style]
        except KeyError:
            pass
    created.alignment = align
    fmt = created.paragraph_format
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(3)
    fmt.line_spacing = 1.35
    if first_line_indent and align == WD_ALIGN_PARAGRAPH.JUSTIFY:
        fmt.first_line_indent = Pt(size * 2)
    if text:
        set_font(created.add_run(text), size=size, east=east, bold=bold)
    return created


def insert_caption(doc: Document, paragraph: Paragraph, text: str) -> None:
    insert_paragraph_before(doc, paragraph, text, size=9.0, bold=True, east=HEI,
                            align=WD_ALIGN_PARAGRAPH.CENTER, first_line_indent=False)


def insert_picture(doc: Document, paragraph: Paragraph, image_path: str,
                   width_cm: float = 15.0) -> bool:
    path = Path(image_path)
    if not path.is_file():
        return False
    new_p = OxmlElement("w:p")
    paragraph._p.addprevious(new_p)
    created = Paragraph(new_p, paragraph._parent)
    created.alignment = WD_ALIGN_PARAGRAPH.CENTER
    try:
        created.add_run().add_picture(str(path), width=Cm(width_cm))
        return True
    except Exception:
        return False


def insert_bullets(doc: Document, paragraph: Paragraph, items: Iterable[str],
                   size: float = 10.5) -> None:
    for item in items:
        created = insert_paragraph_before(
            doc, paragraph, "• " + str(item), size=size,
            align=WD_ALIGN_PARAGRAPH.JUSTIFY, first_line_indent=False)
        created.paragraph_format.left_indent = Pt(size)


# --------------------------------------------------------------------------- #
# 页面 / 页眉页脚
# --------------------------------------------------------------------------- #
def _add_page_field(paragraph: Paragraph) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = "PAGE"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)


def setup_page(doc: Document, header_text: str = "") -> None:
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21.0), Cm(29.7)
    section.left_margin = Cm(2.4)
    section.right_margin = Cm(2.4)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.0)
    footer = section.footer
    footer_paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    footer_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer_paragraph.text = ""
    set_font(footer_paragraph.add_run("第 "), size=8.5, east=SONG)
    _add_page_field(footer_paragraph)
    set_font(footer_paragraph.add_run(" 页"), size=8.5, east=SONG)
    if header_text:
        header = section.header
        paragraph = header.paragraphs[0] if header.paragraphs else header.add_paragraph()
        paragraph.text = ""
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_font(paragraph.add_run(header_text), size=8.5, east=HEI,
                 color=(0x59, 0x59, 0x59))


# --------------------------------------------------------------------------- #
# 数据归一化（兼容 designer 内部结构与 MCP 返回结构）
# --------------------------------------------------------------------------- #
def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "to_dict"):
        try:
            return dict(value.to_dict())
        except Exception:
            return {}
    return {}


#: 极曲线行键别名 → 报告内部规范键（兼容 MCP 工具层命名 alpha_deg/CL/CD/Cm/...）
_ROW_ALIASES: dict[str, tuple[str, ...]] = {
    "AoA": ("alpha_deg", "alpha", "Alpha", "AoA"),
    "CLtot": ("CL", "CLtot", "cl"),
    "CDtot": ("CD", "CDtot", "cd"),
    "CStot": ("CS", "CStot"),
    "CMytot": ("Cm", "CMy", "CMytot", "CMm"),
    "CMxtot": ("Cl", "CMx", "CMxtot"),
    "CMztot": ("Cn", "CMz", "CMztot"),
    "Beta": ("beta_deg", "Beta", "beta"),
    "Mach": ("mach", "Mach"),
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not (isinstance(value, float)
                                                     and math.isnan(value))


def normalize_polar_row(row: dict[str, Any]) -> dict[str, Any]:
    """把一行气动数据补齐为报告内部规范键（不覆盖已有值）。"""
    if not isinstance(row, dict):
        return {}
    normalized = dict(row)
    for canonical, aliases in _ROW_ALIASES.items():
        if _is_number(normalized.get(canonical)):
            continue
        for alias in aliases:
            if _is_number(normalized.get(alias)):
                normalized[canonical] = normalized[alias]
                break
    return normalized


def normalize_polar_rows(rows: Any) -> list[dict[str, Any]]:
    """批量补齐极曲线行键，兼容不同调用方的字段命名。"""
    if not isinstance(rows, list):
        return []
    return [normalize_polar_row(row) for row in rows if isinstance(row, dict)]


def _num(value: Any, digits: int = 2, default: str = "—") -> str:
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if math.isnan(number) or math.isinf(number):
        return default
    return f"{number:.{digits}f}"


def normalize_data(result: dict[str, Any] | None = None,
                   metrics: dict[str, Any] | None = None,
                   spec: Any = None, geometry: Any = None,
                   reference: dict[str, Any] | None = None,
                   data: dict[str, Any] | None = None) -> dict[str, Any]:
    """把多种来源的输入归一化为报告内部结构。"""
    result = _as_dict(result)
    metrics = _as_dict(metrics)
    data = _as_dict(data)
    spec_dict = _as_dict(spec)
    if isinstance(geometry, list):
        # MCP 服务器可能直接传部件列表
        geometry_dict: dict[str, Any] = {"components": geometry}
    else:
        geometry_dict = _as_dict(geometry)

    merged: dict[str, Any] = {}
    for source in (data, result, metrics):
        for key, value in source.items():
            if value is not None and key not in merged:
                merged[key] = value

    # 设计需求
    design = _as_dict(merged.get("design"))
    if not design and spec_dict:
        design = dict(spec_dict)
        design.setdefault("configuration", spec_dict.get("config", "conventional"))
        design.setdefault("configuration_label",
                          {"vtail": "V 尾布局", "conventional": "常规尾翼布局",
                           "flying_wing": "飞翼布局", "canard": "鸭翼布局",
                           "tandem": "串列翼布局"}.get(
                               str(design.get("configuration")), "常规尾翼布局"))
        design.setdefault("name", spec_dict.get("name") or "AI 设计无人机")
        design.setdefault("engine", spec_dict.get("engine", "electric"))
        design.setdefault("assumptions", spec_dict.get("assumptions", []))
    # 几何
    geom = _as_dict(merged.get("geometry"))
    if not geom and geometry_dict:
        geom = dict(geometry_dict)
    components = geom.get("components")
    if not isinstance(components, list):
        components = []
    merged["design"] = design
    merged["geometry"] = geom
    merged["components"] = components
    # 参考量 / 流场
    merged["reference"] = {**(_as_dict(merged.get("reference"))),
                           **(_as_dict(reference))}
    merged["flow"] = _as_dict(merged.get("flow"))
    # 气动
    aero = _as_dict(merged.get("aero"))
    if not aero and isinstance(merged.get("summary"), dict):
        aero = dict(merged["summary"])
    merged["aero"] = aero
    # 极曲线行（兼容 MCP 工具层字段命名：alpha_deg/CL/CD/Cm/...）
    rows = merged.get("rows")
    if not isinstance(rows, list):
        polar = _as_dict(merged.get("polar"))
        rows = polar.get("rows") if isinstance(polar.get("rows"), list) else []
    merged["polar_rows"] = normalize_polar_rows(rows)
    # 稳定性
    stability = _as_dict(merged.get("stability"))
    merged["stability"] = stability
    merged["dynamic_stability"] = _as_dict(merged.get("dynamic_stability"))
    merged["cruise"] = _as_dict(merged.get("cruise"))
    merged["optimization"] = _as_dict(merged.get("optimization"))
    files = _as_dict(merged.get("files"))
    merged["files"] = files
    merged["mode"] = merged.get("mode") or ("offline" if merged.get("offline") else "llm")
    return merged


# --------------------------------------------------------------------------- #
# 图表生成（matplotlib，失败则跳过）
# --------------------------------------------------------------------------- #
def generate_figures(rows: list[dict[str, Any]], figures_dir: Path,
                     logger: Any = None) -> dict[str, str]:
    """生成 CL-α、L/D-α、CD-CL 三张图，返回 {key: path}。"""
    figures: dict[str, str] = {}
    if not rows:
        return figures
    # 若存在 β=0 纵向算例，过滤掉非零侧滑行以避免极曲线折线错乱
    beta_zero = [r for r in rows if abs(float(r.get("Beta", r.get("beta_deg", 0.0)) or 0.0)) < 1e-6]
    if beta_zero:
        rows = beta_zero
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # pragma: no cover
        if logger is not None:
            logger.warn(f"matplotlib 不可用，跳过报告插图: {exc}")
        return figures
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei",
                                       "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    figures_dir.mkdir(parents=True, exist_ok=True)

    def series(*names: str) -> list[float]:
        values: list[float] = []
        for row in rows:
            value = None
            for name in names:
                candidate = row.get(name)
                if isinstance(candidate, (int, float)) and not math.isnan(candidate):
                    value = float(candidate)
                    break
            values.append(float("nan") if value is None else value)
        return values

    alphas = series("AoA", "alpha_deg", "alpha", "Alpha")
    cl = series("CLtot", "CL", "cl")
    cd = series("CDtot", "CD", "cd")
    if not any(not math.isnan(v) for v in alphas):
        return figures
    alpha_limited = [None if math.isnan(a) else a for a in alphas]

    def save(fig, name: str, xlabel: str, ylabel: str, title: str) -> None:
        path = figures_dir / name
        try:
            fig.tight_layout()
            fig.savefig(path, dpi=140)
            figures[name.split(".")[0]] = str(path)
        finally:
            plt.close(fig)

    # 图 1：CL-α
    fig, ax = plt.subplots(figsize=(6.2, 3.6))
    ax.plot(alpha_limited, cl, "o-", color="#1f4e79", markersize=4, linewidth=1.6)
    ax.set_xlabel("迎角 α (°)")
    ax.set_ylabel("升力系数 CL")
    ax.set_title("升力系数随迎角变化曲线")
    ax.grid(True, alpha=0.35)
    save(fig, "fig_cl_alpha.png", "迎角 α (°)", "CL", "CL-α")

    # 图 2：L/D-α
    ld = [c / d if (d and not math.isnan(c) and not math.isnan(d) and abs(d) > 1e-9) else float("nan")
          for c, d in zip(cl, cd)]
    fig, ax = plt.subplots(figsize=(6.2, 3.6))
    ax.plot(alpha_limited, [None if math.isnan(v) else v for v in ld], "s-",
            color="#c00000", markersize=4, linewidth=1.6)
    ax.set_xlabel("迎角 α (°)")
    ax.set_ylabel("升阻比 L/D")
    ax.set_title("升阻比随迎角变化曲线")
    ax.grid(True, alpha=0.35)
    save(fig, "fig_ld_alpha.png", "迎角 α (°)", "L/D", "L/D-α")

    # 图 3：极曲线 CD-CL
    fig, ax = plt.subplots(figsize=(4.8, 4.2))
    ax.plot([None if math.isnan(v) else v for v in cd], cl, "^-",
            color="#548235", markersize=4, linewidth=1.6)
    ax.set_xlabel("阻力系数 CD")
    ax.set_ylabel("升力系数 CL")
    ax.set_title("阻力极曲线")
    ax.grid(True, alpha=0.35)
    save(fig, "fig_polar.png", "CD", "CL", "极曲线")
    return figures


def generate_ga_convergence_figure(history: Any, figures_dir: Path,
                                   logger: Any = None) -> dict[str, str]:
    """生成 GA 收敛曲线（每代最优/平均 L/D），失败返回空 dict。"""
    figures: dict[str, str] = {}
    if not isinstance(history, list) or not history:
        return figures
    generations: list[float] = []
    best_values: list[float] = []
    avg_values: list[float] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        try:
            g_val = float(item.get("gen"))
            b_val = float(item.get("best_ld"))
            a_val = float(item.get("avg_ld"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(g_val) and math.isfinite(b_val) and math.isfinite(a_val)):
            continue
        generations.append(g_val)
        best_values.append(b_val)
        avg_values.append(a_val)
    if len(generations) < 1:
        return figures
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:  # pragma: no cover
        if logger is not None:
            logger.warn(f"matplotlib 不可用，跳过 GA 收敛图: {exc}")
        return figures
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei",
                                       "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    figures_dir.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(6.2, 3.6))
    ax.plot(generations, best_values, "o-", color="#1f4e79", linewidth=1.8,
            markersize=5, label="每代最优 L/D")
    ax.plot(generations, avg_values, "s--", color="#c00000", linewidth=1.4,
            markersize=4, label="每代平均 L/D")
    ax.set_xlabel("进化代数")
    ax.set_ylabel("巡航升阻比 L/D")
    ax.set_title("遗传算法收敛曲线")
    ax.grid(True, alpha=0.35)
    ax.legend(fontsize=8)
    ax.set_xticks([int(value) for value in generations
                   if float(value).is_integer()] or generations)
    path = figures_dir / "fig_ga_convergence.png"
    try:
        fig.tight_layout()
        fig.savefig(path, dpi=140)
        figures["fig_ga_convergence"] = str(path)
    except Exception:  # pragma: no cover
        pass
    finally:
        plt.close(fig)
    return figures


# --------------------------------------------------------------------------- #
# 报告内容块构建
# --------------------------------------------------------------------------- #
def _requirement_table(design: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    configuration = str(design.get("configuration_label")
                        or {"vtail": "V 尾布局", "conventional": "常规尾翼布局",
                            "flying_wing": "飞翼布局", "canard": "鸭翼布局",
                            "tandem": "串列翼布局"}.get(
                                str(design.get("configuration")), "常规布局"))
    engine = str(design.get("engine", ""))
    engine_label = {"electric": "电动（锂电池 + 螺旋桨）", "EJ115": "EJ115 涡喷发动机",
                    "TWP50": "TWP50 涡桨发动机", "turboprop": "涡桨发动机",
                    "turbojet": "涡喷发动机", "piston": "活塞/油动发动机",
                    "hybrid": "油电混合动力"}.get(engine, engine)
    mtow = design.get("mtow_kg")
    altitude = design.get("altitude_m")
    vmin = design.get("speed_min_ms")
    vmax = design.get("speed_max_ms")
    vcru = design.get("speed_cruise_ms")
    rows: list[list[Any]] = []
    if mtow is not None:
        rows.append(["最大起飞重量", f"{_num(mtow, 1)} kg", "设计输入"])
    if design.get("payload_kg") is not None:
        rows.append(["任务载荷质量", f"{_num(design['payload_kg'], 2)} kg", "设计输入"])
    if altitude is not None:
        rows.append(["设计飞行高度", f"{_num(altitude, 0)} m", "ISA 标准大气"])
    if vmin is not None and vmax is not None:
        rows.append(["飞行速度范围", f"{_num(vmin, 1)} ~ {_num(vmax, 1)} m/s", "设计输入"])
    if vcru is not None:
        rows.append(["巡航速度", f"{_num(vcru, 1)} m/s", "速度范围内选取"])
    if design.get("stall_speed_max_ms") is not None:
        rows.append(["最大允许失速速度", f"≤ {_num(design['stall_speed_max_ms'], 1)} m/s", "显式硬约束"])
    rows.append(["气动布局", configuration, "需求解析"])
    if engine_label:
        rows.append(["动力形式", engine_label, "需求解析"])
    if design.get("static_margin") is not None:
        rows.append(["纵向静稳定裕度目标",
                     f"{_num(float(design['static_margin']) * 100.0, 1)} % MAC", "设计约束"])
    if design.get("max_span_m") is not None:
        span_op = str(design.get("span_operator") or "le").lower()
        span_sym = {"le": "≤", "ge": "≥", "eq": "="}.get(span_op, "≤")
        span_label = {"le": "翼展上限", "ge": "翼展下限", "eq": "翼展要求"}.get(span_op, "翼展限制")
        rows.append([span_label, f"{span_sym} {_num(design['max_span_m'], 2)} m", "设计约束"])
    if design.get("airfoil_root"):
        rows.append(["翼型", str(design["airfoil_root"]), "需求解析 / 自动选型"])
    selection = design.get("airfoil_selection")
    if isinstance(selection, dict) and selection.get("name"):
        detail = str(selection.get("reason") or "")
        if selection.get("reynolds"):
            detail += f"；Re≈{float(selection['reynolds']):.0f}"
        if selection.get("mach"):
            detail += f"，Ma≈{float(selection['mach']):.3f}"
        rows.append(["翼型选型依据", detail.strip("；"), "翼型库（本机 Profili/内置）"])
    return ["项目", "要求", "来源/说明"], rows


def _geometry_table(design: dict[str, Any], geometry: dict[str, Any],
                    reference: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    wing = _as_dict(geometry.get("wing"))
    fuselage = _as_dict(geometry.get("fuselage"))
    sizing = _as_dict(geometry.get("sizing"))
    rows: list[list[Any]] = []

    def add(name: str, value: Any, unit: str = "") -> None:
        if value is not None:
            rows.append([name, f"{value}", unit])

    if wing:
        add("机翼面积 S", _num(sizing.get("area_m2", wing.get("area_m2")), 3), "m²")
        add("翼展 b", _num(wing.get("span_m"), 3), "m")
        add("展弦比 AR", _num(sizing.get("aspect_ratio", wing.get("aspect_ratio")), 2), "—")
        add("根弦长 Cr", _num(wing.get("root_chord_m"), 3), "m")
        add("尖弦长 Ct", _num(wing.get("tip_chord_m"), 3), "m")
        if wing.get("trimmed_to_fuselage"):
            add("机翼根部 Y 偏移", _num(wing.get("root_y_m"), 3), "m")
            add("机翼暴露气动面积", _num(wing.get("exposed_area_m2"), 3), "m²")
            add("机翼暴露展长", _num(wing.get("exposed_span_m"), 3), "m")
            add("根部裁剪", "机翼/辅助升力面按机身截面真实壁面半宽外移并贴合裁剪", "")
        add("平均气动弦 MAC", _num(sizing.get("mac_m", wing.get("mac_m")), 4), "m")
        add("机翼后掠角", _num(wing.get("sweep_deg"), 1), "°")
        add("机翼上反角", _num(wing.get("dihedral_deg"), 1), "°")
        if wing.get("twist_deg") not in (None, 0, 0.0):
            add("翼尖几何扭转（洗出）", _num(wing.get("twist_deg"), 2), "°")
        if wing.get("incidence_deg") not in (None, 0, 0.0):
            add("主翼安装角", _num(wing.get("incidence_deg"), 2), "°")
        add("翼型", wing.get("airfoil"), "—")
    winglet = _as_dict(geometry.get("winglet"))
    if winglet:
        add("对称翼梢小翼高度", _num(winglet.get("panel_height_m"), 3), "m")
        add("翼梢小翼双侧总面积", _num(winglet.get("area_m2"), 4), "m²")
        add("翼梢小翼外倾角", _num(winglet.get("cant_deg"), 1), "°")
    if fuselage:
        add("机身长度", _num(fuselage.get("length_m"), 3), "m")
        add("机身最大直径", _num(fuselage.get("max_diameter_m"), 3), "m")
        if fuselage.get("style_label"):
            add("机身外形规则", str(fuselage.get("style_label")), "")
        if fuselage.get("length_diameter_ratio") is not None:
            add("机身长径比", _num(fuselage.get("length_diameter_ratio"), 2), "")
        if fuselage.get("rationale"):
            add("机身规则依据", str(fuselage.get("rationale")), "")
    vtail = _as_dict(geometry.get("vtail"))
    if vtail:
        v_area = vtail.get("total_area_m2") or vtail.get("area_m2")
        if v_area is None and vtail.get("panel_span_m"):
            v_area = (
                ((vtail.get("root_chord_m") or 0) + (vtail.get("tip_chord_m") or 0))
                * float(vtail.get("panel_span_m") or 0)
            )
        add("V 尾单侧展长", _num(vtail.get("panel_span_m"), 3), "m")
        add("V 尾上反角", _num(vtail.get("dihedral_deg"), 1), "°")
        add("V 尾总面积", _num(v_area, 3), "m²")
    htail = _as_dict(geometry.get("htail"))
    if htail:
        h_area = htail.get("area_m2") or htail.get("full_area_m2")
        if h_area is None and htail.get("span_m"):
            h_area = (
                0.5 * ((htail.get("root_chord_m") or 0) + (htail.get("tip_chord_m") or 0))
                * float(htail.get("span_m") or 0)
            )
        add("平尾面积（完整）", _num(h_area, 3), "m²")
        add("平尾展长", _num(htail.get("span_m"), 3), "m")
        if htail.get("trimmed_to_fuselage"):
            add("平尾根部 Y 偏移", _num(htail.get("root_y_m"), 3), "m")
            add("平尾暴露气动面积", _num(htail.get("exposed_area_m2"), 3), "m²")
    canard = _as_dict(geometry.get("canard"))
    if canard:
        add("鸭翼面积", _num(canard.get("area_m2") or 0.5 * ((canard.get("root_chord_m") or 0) +
                                      (canard.get("tip_chord_m") or 0)) *
                             (canard.get("span_m") or 0), 3), "m²")
        add("鸭翼展长", _num(canard.get("span_m"), 3), "m")
        add("鸭翼安装角", _num(canard.get("incidence_deg"), 2), "°")
        add("鸭翼翼型", canard.get("airfoil"), "—")
        if sizing.get("canard_volume_coeff") is not None:
            add("鸭翼容积系数 Vc", _num(sizing.get("canard_volume_coeff"), 3), "—")
    tandem = _as_dict(geometry.get("tandem_wing"))
    if tandem:
        add("串列后翼面积", _num(tandem.get("area_m2") or 0.5 * ((tandem.get("root_chord_m") or 0) +
                                      (tandem.get("tip_chord_m") or 0)) *
                             (tandem.get("span_m") or 0), 3), "m²")
        add("串列后翼展长", _num(tandem.get("span_m"), 3), "m")
        add("双升力面总有效面积", _num(sizing.get("effective_lifting_area_m2"), 3), "m²")
        if sizing.get("vertical_stagger_mac") is not None:
            add("前后翼高低错位", _num(sizing.get("vertical_stagger_mac"), 3), "MAC")
        add("串列后翼翼型", tandem.get("airfoil"), "—")
    vtail_conv = _as_dict(geometry.get("vtail_conventional"))
    vtail_right = _as_dict(geometry.get("vtail_right"))
    if vtail_conv:
        left_area = _num(vtail_conv.get("area_m2"), 3)
        left_raw = vtail_conv.get("area_m2")
        right_raw = vtail_right.get("area_m2") if vtail_right else None
        if vtail_right:
            total_raw = ((float(left_raw) if _is_number(left_raw) else 0.0) +
                         (float(right_raw) if _is_number(right_raw) else 0.0))
            total_area = _num(total_raw, 3) if total_raw else left_area
        else:
            total_area = left_area
        add("垂尾布局", "双垂尾" if vtail_right else "单垂尾", "")
        add("垂尾总面积" if vtail_right else "垂尾面积", _num(total_area, 3) if total_area is not None else None, "m²")
        if vtail_right:
            add("单片垂尾面积", left_area, "m²")
        add("垂尾展长", _num(vtail_conv.get("span_m"), 3), "m")
        add("垂尾容量系数 Vv", _num(vtail_conv.get("volume_coeff"), 4), "—")
        add("垂尾容量目标", _num(vtail_conv.get("volume_target"), 4), "—")
    if reference:
        add("参考面积 Sref", _num(reference.get("sref_m2"), 4), "m²")
        if tandem:
            add("参考面积约定", "串列翼以双升力面（前翼+后翼）总面积作为参考面积 Sref", "")
        elif wing.get("trimmed_to_fuselage"):
            add("参考面积约定", "Sref 仍为完整机翼面积；升力面为裁剪后的暴露机翼", "")
        add("参考弦长 Cref", _num(reference.get("cref_m"), 4), "m")
        add("参考展长 Bref", _num(reference.get("bref_m"), 4), "m")
    return ["参数", "数值", "单位"], rows


def _component_table(components: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    rows: list[list[Any]] = []
    role_labels = {"fuselage": "机身", "wing": "机翼", "htail": "平尾",
                   "vtail": "垂尾", "vtail_pair": "V 尾", "winglet": "翼梢小翼",
                   "canard": "鸭翼", "tandem_wing": "串列后翼"}
    for component in components:
        role = str(component.get("role", ""))
        params = _as_dict(component.get("params"))
        summary_bits: list[str] = []
        if "span_m" in params:
            summary_bits.append(f"展长 {_num(params.get('span_m'), 2)} m")
        if "area_m2" in params:
            summary_bits.append(f"面积 {_num(params.get('area_m2'), 3)} m²")
        if "panel_span_m" in params:
            summary_bits.append(f"单侧展长 {_num(params.get('panel_span_m'), 2)} m")
        if "length_m" in params:
            summary_bits.append(f"长 {_num(params.get('length_m'), 2)} m")
        if "max_diameter_m" in params:
            summary_bits.append(f"最大直径 {_num(params.get('max_diameter_m'), 2)} m")
        if "dihedral_deg" in params:
            summary_bits.append(f"上反 {_num(params.get('dihedral_deg'), 0)}°")
        controls = component.get("control_surfaces") or []
        if controls:
            summary_bits.append("操纵面: " + "、".join(
                str(item.get("name")) for item in controls if isinstance(item, dict)))
        rows.append([str(component.get("name") or role),
                     role_labels.get(role, role),
                     "；".join(summary_bits)])
    return ["部件", "类型", "主要参数"], rows


def _analysis_setup_table(reference: dict[str, Any], flow: dict[str, Any],
                          design: dict[str, Any],
                          polar_rows: list[dict[str, Any]] | None = None) -> tuple[list[str], list[list[Any]]]:
    rows = [
        ["求解器", "VSPAERO（VLM 薄面涡格法）", "—"],
        ["参考面积 Sref", _num(reference.get("sref_m2"), 4), "m²"],
        ["参考弦长 Cref", _num(reference.get("cref_m"), 4), "m"],
        ["参考展长 Bref", _num(reference.get("bref_m"), 4), "m"],
        ["重心位置 Xcg", _num(reference.get("xcg_m"), 3), "m"],
        ["来流速度 V", _num(flow.get("velocity_ms"), 2), "m/s"],
        ["飞行高度", _num(flow.get("altitude_m"), 0), "m"],
        ["大气密度 ρ", _num(flow.get("density_kgm3"), 4), "kg/m³"],
        ["马赫数 Ma", _num(flow.get("mach"), 3), "—"],
    ]
    aoa_start = design.get("aoa_start")
    aoa_end = design.get("aoa_end")
    aoa_npts = design.get("aoa_npts")
    if not aoa_npts and polar_rows:
        alphas = [float(r["AoA"]) for r in polar_rows if isinstance(r, dict) and r.get("AoA") is not None]
        if alphas:
            aoa_start, aoa_end, aoa_npts = min(alphas), max(alphas), len(alphas)
    if aoa_npts:
        rows.append(["迎角范围", f"{_num(aoa_start, 1)} ~ {_num(aoa_end, 1)}", "°"])
    return ["项目", "数值", "单位"], rows


def _polar_table(rows: list[dict[str, Any]], limit: int = 12) -> tuple[list[str], list[list[Any]]]:
    headers = ["α (°)", "CL", "CD", "L/D", "CMy", "CS"]
    selected: list[list[Any]] = []
    valid_rows = [normalize_polar_row(row) for row in rows if isinstance(row, dict)]
    beta_zero = [r for r in valid_rows if abs(float(r.get("Beta", 0.0) or 0.0)) < 1e-6]
    if beta_zero:
        valid_rows = beta_zero
    step = max(1, len(valid_rows) // limit) if len(valid_rows) > limit else 1
    for row in valid_rows[::step][:limit]:
        cl = row.get("CLtot", row.get("CL"))
        cd = row.get("CDtot", row.get("CD"))
        ld = None
        try:
            if cl is not None and cd is not None and abs(float(cd)) > 1e-9:
                ld = float(cl) / float(cd)
        except (TypeError, ValueError):
            ld = None
        selected.append([
            _num(row.get("AoA"), 2),
            _num(cl, 4),
            _num(cd, 5),
            _num(ld, 2),
            _num(row.get("CMytot", row.get("CMy")), 4),
            _num(row.get("CStot", row.get("CS")), 4),
        ])
    return headers, selected


def _key_metrics_table(aero: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    rows = [
        ["最大升力系数 CLmax", _num(aero.get("cl_max"), 3), "—"],
        ["CLmax 对应迎角", _num(aero.get("alpha_at_cl_max_deg"), 2), "°"],
        ["零迎角升力系数 CL0", _num(aero.get("cl_at_zero_deg"), 4), "—"],
        ["升力线斜率 CLα", _num(aero.get("cl_alpha_per_rad"), 3), "1/rad"],
        ["零升阻力系数 CD0", _num(aero.get("cd0_estimate", aero.get("cd_min")), 5), "—"],
        ["最大升阻比 (L/D)max", _num(aero.get("ld_max"), 2), "—"],
        ["(L/D)max 对应迎角", _num(aero.get("alpha_at_ld_max_deg"), 2), "°"],
        ["零升迎角 α0", _num(aero.get("alpha_zero_lift_deg"), 2), "°"],
    ]
    return ["气动参数", "数值", "单位"], rows


def _stability_table(stability: dict[str, Any], design: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    derivatives = _as_dict(stability.get("derivatives"))
    static_margin = stability.get("static_margin")
    rows = [
        ["纵向静稳定裕度 SM", _num(static_margin * 100.0 if static_margin is not None else None, 2), "% MAC"],
        ["SM 设计目标", _num(float(design.get("static_margin", 0)) * 100.0
                            if design.get("static_margin") is not None else None, 1), "% MAC"],
        ["焦点/中性点位置 Xnp", _num(stability.get("neutral_point_m"), 3), "m"],
        ["设计重心位置 Xcg", _num(stability.get("xcg_m"), 3), "m"],
        ["纵向静稳定性", "稳定" if stability.get("stable") else
         ("不稳定" if stability.get("stable") is False else "—"), "—"],
        ["CLα", _num(derivatives.get("cl_alpha_per_rad"), 3), "1/rad"],
        ["CMα", _num(derivatives.get("cm_alpha_per_rad"), 3), "1/rad"],
        ["CLq", _num(derivatives.get("cl_q"), 3), "1/rad"],
        ["CMq", _num(derivatives.get("cm_q"), 3), "1/rad"],
        ["Cnβ（航向静稳定）", _num(derivatives.get("cn_beta_per_rad"), 4), "1/rad"],
        ["Cyβ（侧力导数）", _num(derivatives.get("cy_beta_per_rad"), 4), "1/rad"],
        ["估算方法", str(stability.get("sm_method") or "VSPAERO 稳定性导数"), "—"],
    ]
    return ["稳定性参数", "数值", "单位"], rows


def _ga_bounds_table(ga_meta: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    """GA 变量边界与最优基因取值表。"""
    bounds = _as_dict(ga_meta.get("bounds"))
    best_genome = _as_dict(ga_meta.get("best_genome"))
    labels = {
        "wing_area_m2": "机翼面积 S (m²)",
        "aspect_ratio": "展弦比 AR",
        "taper_ratio": "梢根比 λ",
        "sweep_deg": "后掠角 (°)",
        "dihedral_deg": "上反角 (°)",
        "tail_scale": "尾翼面积比",
        "tail_dihedral_deg": "V 尾上反角 (°)",
        "twist_deg": "翼尖扭转角 (°)",
        "winglet_scale": "翼梢小翼比例",
        "canard_area_scale": "鸭翼面积比例",
        "canard_incidence_deg": "鸭翼安装角 (°)",
        "tandem_rear_scale": "串列后翼面积比例",
        "tandem_decalage_deg": "串列翼安装角差 (°)",
    }
    rows: list[list[Any]] = []
    for name, item in bounds.items():
        item = _as_dict(item)
        rows.append([
            labels.get(name, name),
            _num(item.get("baseline"), 3),
            _num(item.get("low"), 3),
            _num(item.get("high"), 3),
            _num(best_genome.get(name), 3),
        ])
    return ["设计变量", "基线值", "下限", "上限", "最优值"], rows


def _ga_history_table(history: Any) -> tuple[list[str], list[list[Any]]]:
    """GA 每代收敛历史表。"""
    rows: list[list[Any]] = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        rows.append([
            item.get("gen"),
            _num(item.get("best_fitness"), 3),
            _num(item.get("best_ld"), 2),
            _num(item.get("avg_ld"), 2),
            _num(item.get("worst_ld"), 2),
            item.get("evaluations"),
            _num(item.get("elapsed_s"), 1),
        ])
    return ["代", "最优适应度", "最优 L/D", "平均 L/D", "最差 L/D",
            "累计评估", "累计耗时 (s)"], rows


def _optimization_table(optimization: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    rows: list[list[Any]] = []
    baseline = _as_dict(optimization.get("baseline"))
    best = _as_dict(optimization.get("best"))
    if baseline:
        rows.append(["基准方案", _num(baseline.get("area_m2"), 3), "m²",
                     _num(baseline.get("aspect_ratio"), 2), _num(baseline.get("ld_cruise"), 2)])
    if best:
        rows.append(["解析优化方案", _num(best.get("area_m2"), 3), "m²",
                     _num(best.get("aspect_ratio"), 2), _num(best.get("ld_cruise"), 2)])
    if optimization.get("improvement_ratio") is not None:
        rows.append(["巡航升阻比提升", _num(float(optimization["improvement_ratio"]) * 100.0, 2),
                     "%", "—", "—"])
    return ["方案", "机翼面积", "单位", "展弦比", "巡航 L/D"], rows


def _files_table(files: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    labels = {"vsp3": "OpenVSP 模型", "stl": "STL 几何", "csv": "退化几何 CSV",
              "polar": "VSPAERO 极曲线", "stab": "稳定性导数"}
    rows = [[labels.get(key, key), str(value)] for key, value in files.items() if value]
    return ["文件类型", "路径"], rows


def _criteria_table(criteria: dict[str, Any], key: str) -> tuple[list[str], list[list[Any]]]:
    rows = _as_dict(criteria.get(key)).get("rows") or []
    return ["项目", "数值", "单位", "约束/目标", "判定"], rows


def _criteria_checks_table(criteria: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    rows = []
    for item in criteria.get("checks") or []:
        if str(item.get("status")) == "pass":
            continue
        rows.append([
            str(item.get("name", "")),
            _num(item.get("value"), 4) if _is_number(item.get("value")) else "—",
            str(item.get("unit", "")),
            f"{item.get('low', '—')} ~ {item.get('high', '—')}",
            str(item.get("status", "")),
            str(item.get("note", "")),
        ])
    return ["项目", "数值", "单位", "约束范围", "判定", "说明"], rows


def _design_iterations_table(iterations: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    rows = []
    for item in iterations:
        summary = _as_dict(item.get("summary"))
        rows.append([
            item.get("round", ""),
            _num(item.get("area_m2"), 3),
            _num(item.get("span_m"), 3),
            item.get("overall", ""),
            f"pass {summary.get('pass', '')} / warn {summary.get('warn', '')} / fail {summary.get('fail', '')}",
        ])
    return ["轮次", "机翼面积 (m²)", "翼展 (m)", "总体判定", "准则通过/警告/失败"], rows


def _typed_requirements_table(design: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    reqset = _as_dict(design.get("requirement_set"))
    rows = []
    for item in reqset.get("constraints") or []:
        source = _as_dict(item.get("source"))
        rows.append([
            str(item.get("id", "")),
            str(item.get("quantity", "")),
            _num(item.get("value_si"), 5) if _is_number(item.get("value_si")) else "—",
            str(item.get("unit_si", "")),
            str(source.get("quote", ""))[:50],
            "已确认" if item.get("confirmed") else "待确认",
        ])
    return ["需求 ID", "量", "SI 值", "单位", "原文片段", "确认状态"], rows


def _stability_iterations_table(iterations: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    rows = []
    for item in iterations:
        rows.append([
            item.get("round", ""),
            str(item.get("pitch", "")),
            _num(item.get("sm") * 100.0, 2) if _is_number(item.get("sm")) else "—",
            _num(item.get("cma"), 4) if _is_number(item.get("cma")) else "—",
            str(item.get("yaw", "")),
            _num(item.get("cnb"), 4) if _is_number(item.get("cnb")) else "—",
            "；".join(item.get("changes") or []) or "校核",
        ])
    return ["轮次", "俯仰", "SM (%)", "CMα", "航向", "Cnβ", "本轮调整/动作"], rows


def build_blocks(data: dict[str, Any], figures: dict[str, str],
                 logger: Any = None) -> dict[str, list[tuple]]:
    """构建占位符 → 内容块列表。"""
    design = data.get("design", {})
    geometry = data.get("geometry", {})
    components = data.get("components", [])
    reference = data.get("reference", {})
    flow = data.get("flow", {})
    aero = data.get("aero", {})
    stability = data.get("stability", {})
    cruise = data.get("cruise", {})
    optimization = data.get("optimization", {})
    files = data.get("files", {})
    polar_rows = data.get("polar_rows", [])
    date_text = datetime.now().strftime("%Y 年 %m 月 %d 日")
    title = str(data.get("title") or design.get("name") or "无人机气动设计分析报告")
    blocks: dict[str, list[tuple]] = {}

    # 封面
    blocks["{%TITLE%}"] = [("para", title, 26, "center", HEI, True)]
    blocks["{%SUBTITLE%}"] = [("para", "气动设计分析报告", 20, "center", HEI, True)]
    vsp_ver_raw = str(_as_dict(data.get("geometry")).get("openvsp_version") or "OpenVSP 3.51.3").strip()
    tool_banner = vsp_ver_raw if "VSPAERO" in vsp_ver_raw else f"{vsp_ver_raw} + VSPAERO"
    meta_lines = [
        f"设计任务：{design.get('name', '')}",
        f"气动布局：{design.get('configuration_label', '')}",
        f"设计工具：{tool_banner}",
        f"报告日期：{date_text}",
    ]
    blocks["{%META%}"] = [("para", line, 11, "center", SONG, False) for line in meta_lines]

    # 1 需求
    requirement_blocks: list[tuple] = []
    mtow = _num(design.get("mtow_kg"), 1)
    altitude = _num(design.get("altitude_m"), 0)
    vmin = _num(design.get("speed_min_ms"), 1)
    vmax = _num(design.get("speed_max_ms"), 1)
    requirement_blocks.append((
        "para",
        f"本报告针对一架 {mtow} kg 级、{design.get('configuration_label', '常规布局')}的无人机，"
        f"设计飞行高度 {altitude} m、飞行速度 {vmin}~{vmax} m/s。"
        "依据给定需求完成机翼/尾翼/机身参数 sizing、OpenVSP 三维建模、"
        "VSPAERO 气动特性计算以及纵向静稳定性校核，并给出解析优化建议。",
        10.5, "justify", SONG, False))
    assumptions = design.get("assumptions") or []
    if assumptions:
        requirement_blocks.append(("para", "主要设计假设：", 10.5, "justify", HEI, True))
        requirement_blocks.extend(("bullet", str(item), 10.5, "left", SONG, False)
                                  for item in assumptions[:8])
        if len(assumptions) > 8:
            requirement_blocks.append((
                "para",
                f"（其余 {len(assumptions) - 8} 项假设已省略，共 {len(assumptions)} 项）",
                9.5, "justify", SONG, False))
    requirement_blocks.append(("table", *_requirement_table(design)))
    typed_req = _typed_requirements_table(design)
    if typed_req[1]:
        requirement_blocks.append(("caption", "表 1-1 类型化任务需求（MissionSpec v3，SI 归一化）"))
        requirement_blocks.append(("table", *typed_req))
    mission_sizing = _as_dict(data.get("mission_sizing"))
    if mission_sizing.get("ok"):
        ms_rec = _as_dict(mission_sizing.get("recommended"))
        ms_ws = _as_dict(mission_sizing.get("wing_loading_n_m2"))
        ms_ec = _as_dict(mission_sizing.get("energy_closure"))
        ms_rows = [
            ["优化目标优先级", str(mission_sizing.get("objective_priority", "balanced")), "任务驱动"],
            ["主导约束", str(mission_sizing.get("dominant_constraint", "—")), "W/S 约束图"],
            ["选定翼载 W/S", f"{_num(ms_ws.get('chosen'), 1)} N/m²",
             f"失速上限 {_num(ms_ws.get('stall_max'), 1)} N/m²"],
            ["推荐翼面积 / AR / 后掠",
             f"{_num(ms_rec.get('wing_area_m2'), 3)} m² / {_num(ms_rec.get('aspect_ratio'), 2)} / {_num(ms_rec.get('sweep_deg'), 1)}°",
             f"预估巡航 L/D={_num(ms_rec.get('ld_cruise_est'), 1)}"],
            ["预估航时 / 航程",
             f"{_num(ms_ec.get('estimated_endurance_h'), 2)} h / {_num(ms_ec.get('estimated_range_km'), 0)} km",
             f"可用能源质量 {_num(ms_ec.get('available_energy_mass_kg'), 1)} kg"],
        ]
        requirement_blocks.append(("caption", "表 1-2 任务约束图（W/S - P/W）与能量闭合预估"))
        requirement_blocks.append(("table", ["项目", "数值/结论", "说明"], ms_rows))
    layout_cmp = _as_dict(data.get("layout_comparison"))
    if layout_cmp.get("comparison"):
        cmp_rows = [
            [
                str(r.get("label", r.get("configuration", ""))),
                "可行" if r.get("feasible") else "超限",
                _num(r.get("wing_area_m2"), 3),
                _num(r.get("aspect_ratio"), 2),
                _num(r.get("ld_cruise_est"), 1),
                _num(r.get("v_stall_est_ms"), 1),
                _num(r.get("score"), 1),
            ]
            for r in layout_cmp.get("comparison") or []
        ]
        requirement_blocks.append(("caption", "表 1-3 跨气动布局定量权衡对比"))
        requirement_blocks.append(("table", ["构型", "可行性", "翼面积(m²)", "AR", "预估L/D", "失速(m/s)", "综合分"], cmp_rows))
        if layout_cmp.get("recommendation_reason"):
            requirement_blocks.append(("para", "布局权衡建议：" + str(layout_cmp["recommendation_reason"]),
                                       10.0, "justify", SONG, False))
    blocks["{%REQUIREMENTS%}"] = requirement_blocks

    # 2 几何
    param_blocks: list[tuple] = [
        ("para", "全机主要几何参数如表 2 所示，几何模型由 OpenVSP Python API 参数化生成。",
         10.5, "justify", SONG, False),
        ("table", *_geometry_table(design, geometry, reference)),
    ]
    if components:
        param_blocks.append(("caption", "表 3  部件组成"))
        param_blocks.append(("table", *_component_table(components)))
    blocks["{%PARAMS%}"] = param_blocks

    # 3 计算设置
    has_fuselage = bool(_as_dict(geometry.get("fuselage")))
    setup_text = (
        "采用 VSPAERO 涡格法（VLM）计算机翼、辅助升力面与尾翼的定常气动特性；"
        + ("机身按厚体处理、不参与升力面网格。" if has_fuselage else "无独立机身飞翼构型直接对主翼与翼梢小翼开展薄面求解。")
        + "计算设置见表 4。"
    )
    setup_blocks: list[tuple] = [
        ("para", setup_text, 10.5, "justify", SONG, False),
        ("table", *_analysis_setup_table(reference, flow, design, polar_rows=polar_rows)),
    ]
    vspaero_meta = _as_dict(data.get("vspaero"))
    if vspaero_meta.get("run_id"):
        setup_blocks.append((
            "para",
            f"运行标识 run_id={vspaero_meta.get('run_id')}；"
            f"输入指纹={vspaero_meta.get('input_fingerprint') or '—'}；"
            f"独立运行目录={vspaero_meta.get('run_dir') or '—'}。",
            9.2, "justify", SONG, False))
    if cruise.get("cl_cruise") is not None:
        visc_part = (
            f"；计入全机粘性部件寄生阻力后估算巡航 L/D≈{_num(cruise.get('ld_cruise_viscous_est'), 2)}"
            + (f"、需用功率约 {_num(cruise.get('power_required_viscous_kw'), 2)} kW" if cruise.get("power_required_viscous_kw") is not None else "")
            if cruise.get("ld_cruise_viscous_est") is not None else ""
        )
        setup_blocks.append((
            "para",
            f"巡航状态按 CL={_num(cruise.get('cl_cruise'), 4)} 计算，"
            f"VSPAERO 无粘巡航升阻比 L/D={_num(cruise.get('ld_cruise'), 2)}，"
            f"理论需用功率约 {_num(cruise.get('power_required_kw'), 2)} kW{visc_part}。",
            10.5, "justify", SONG, False))
    blocks["{%ANALYSIS_SETUP%}"] = setup_blocks

    # 4 结果
    result_blocks: list[tuple] = []
    if polar_rows:
        result_blocks.append(("para", "VSPAERO 计算得到的纵向气动特性如表 5、表 6 所示，"
                                      "对应曲线见图 1~图 3。", 10.5, "justify", SONG, False))
        result_blocks.append(("caption", "表 5  极曲线计算结果"))
        result_blocks.append(("table", *_polar_table(polar_rows)))
        result_blocks.append(("caption", "表 6  关键气动参数"))
        result_blocks.append(("table", *_key_metrics_table(aero)))
        if figures.get("fig_cl_alpha"):
            result_blocks.append(("image", figures["fig_cl_alpha"], "图 1  升力系数随迎角变化曲线"))
        if figures.get("fig_ld_alpha"):
            result_blocks.append(("image", figures["fig_ld_alpha"], "图 2  升阻比随迎角变化曲线"))
        if figures.get("fig_polar"):
            result_blocks.append(("image", figures["fig_polar"], "图 3  阻力极曲线"))
    else:
        result_blocks.append(("para", "未获得有效 VSPAERO 极曲线数据，本报告仅列出解析估算结果。",
                              10.5, "justify", SONG, False))
    aero_corr = _as_dict(data.get("aero_corrections"))
    if aero_corr:
        cd0_b = _as_dict(aero_corr.get("cd0_buildup"))
        corr_rows = [
            ["三维粘性有效最大升力 CLmax_eff", _num(aero_corr.get("cl_max_effective"), 3),
             str(_as_dict(aero_corr.get("airfoil_2d")).get("source") or "DATCOM 粘性修正")],
            ["VSPAERO 扫描最大 CL（无粘线性区）", _num(aero_corr.get("cl_max_in_scan"), 3),
             "位于扫描边界（非真实失速）" if aero_corr.get("cl_max_at_scan_boundary") else "扫描内峰值"],
            ["部件积累零升阻力 CD0_buildup", _num(cd0_b.get("cd0_total"), 5),
             f"Re≈{_num(cd0_b.get('re_wing'), 0)}，Ma={_num(cd0_b.get('mach'), 3)}"],
            ["含机身/杂项粘性修正巡航 L/D", _num(cruise.get("ld_cruise_viscous_est"), 2),
             f"VSPAERO 原始巡航 L/D={_num(cruise.get('ld_cruise'), 2)}"],
        ]
        result_blocks.append(("caption", "表 6-1 粘性失速与部件寄生阻力修正摘要"))
        result_blocks.append(("table", ["修正项", "数值", "来源/说明"], corr_rows))
        for warn_item in (aero_corr.get("warnings") or [])[:4]:
            result_blocks.append(("bullet", str(warn_item), 9.5, "left", SONG, False))
    decision = _as_dict(data.get("design_decision"))
    if decision:
        ev_st = str(decision.get("evidence_status", "incomplete"))
        feas_st = str(decision.get("feasibility_status", "unknown"))
        rec_st = str(decision.get("recommendation_status", "diagnostic_only"))
        ev_note = (
            "核心硬约束已绑定 VSPAERO 运行标识与结果文件，但仍处于概念设计 VLM 级别，工程放行前需 CFD/风洞与结构校核。"
            if ev_st == "complete"
            else "部分检查尚未绑定完整证据或硬约束未全部满足，当前结论仅供诊断参考，不可直接作为工程放行依据。"
        )
        result_blocks.insert(0, (
            "para",
            f"可靠设计状态：任务={decision.get('task_status', '—')}；可行性={feas_st}；"
            f"证据={ev_st}；推荐级别={rec_st}。{ev_note}",
            10.5, "justify", SONG, False))
    blocks["{%RESULTS%}"] = result_blocks

    # 5 稳定性
    stability_blocks: list[tuple] = [("table", *_stability_table(stability, design))]
    static_margin = stability.get("static_margin")
    if _is_number(static_margin):
        target_sm = design.get("static_margin")
        verdict = "满足" if (_is_number(target_sm) and
                             abs(float(static_margin) - float(target_sm)) <= 0.03) \
            else "偏离"
        stability_blocks.append((
            "para",
            f"设计重心 Xcg={_num(stability.get('xcg_m'), 3)} m、焦点 Xnp="
            f"{_num(stability.get('neutral_point_m'), 3)} m，静稳定裕度 "
            f"SM={_num(float(static_margin) * 100.0, 2)}% MAC，"
            f"相对设计目标{verdict}目标要求；纵向静稳定性"
            f"{'满足要求' if stability.get('stable') else '需进一步调整重心或尾容量'}。",
            10.5, "justify", SONG, False))
    trim_info = _as_dict(data.get("trim"))
    if trim_info.get("available"):
        stability_blocks.append((
            "para",
            f"巡航零舵偏配平分析：零升力矩 CM0={_num(trim_info.get('cm0'), 4)}，"
            f"巡航点（CL={_num(trim_info.get('cl_cruise'), 3)}）力矩 CM={_num(trim_info.get('cm_at_cruise'), 4)}，"
            f"自然配平升力系数 CL_trim={_num(trim_info.get('cl_trim'), 3)}。{trim_info.get('note', '')}",
            10.5, "justify", SONG, False))
    criteria = _as_dict(data.get("design_criteria"))
    if criteria:
        stability_blocks.append((
            "para",
            "本节同时按经验设计准则检查机翼、尾翼、静稳定性、飞行品质与操纵性；"
            "动态特性由 VSPAERO 稳定性导数做简化二自由度估算，属于概念设计级结果。",
            10.5, "justify", SONG, False))
        for key, title in (
                ("wing", "表 5-1 机翼参数与经验约束"),
                ("tail", "表 5-2 尾翼参数与尾容量"),
                ("stability", "表 5-3 静稳定性参数"),
                ("flying_qualities", "表 5-4 飞行品质与动态稳定性估算"),
                ("controllability", "表 5-5 操纵性估算")):
            section = _as_dict(criteria.get(key))
            if section.get("rows"):
                stability_blocks.append(("caption", title))
                stability_blocks.append(("table", *_criteria_table(criteria, key)))
        checks_table = _criteria_checks_table(criteria)
        if checks_table[1]:
            stability_blocks.append(("caption", "表 5-6 未通过或需关注的准则"))
            stability_blocks.append(("table", *checks_table))
        elif criteria.get("overall") == "pass":
            stability_blocks.append(("para", "所有经验准则检查通过。",
                                     10.5, "justify", SONG, False))
    dyn = _as_dict(data.get("dynamic_stability"))
    dyn_modes = _as_dict(dyn.get("modes"))
    if dyn_modes:
        dyn_inertia = _as_dict(dyn.get("inertia_kgm2"))
        dyn_deriv = _as_dict(dyn.get("derivatives"))
        dyn_dist = _as_dict(dyn.get("disturbance"))
        stability_blocks.append((
            "para",
            f"动稳定性与操纵性专项分析（{dyn.get('solver_label', '参数化分析')}）："
            f"三轴转动惯量 Ix={_num(dyn_inertia.get('ix'), 3)} kg·m²、"
            f"Iy={_num(dyn_inertia.get('iy'), 3)} kg·m²、"
            f"Iz={_num(dyn_inertia.get('iz'), 3)} kg·m²；"
            f"受迫扰动工况为{dyn_dist.get('label', '升降舵脉冲')}"
            f"（幅值 {_num(dyn_dist.get('amplitude'), 2)}，脉宽 {_num(dyn_dist.get('pulse_width_s'), 2)} s，"
            f"仿真时长 {_num(dyn_dist.get('sim_time_s'), 1)} s）。"
            f"五模态特征值与 MIL-F-8785C 飞行品质评定见表 5-7。",
            10.5, "justify", SONG, False))
        dyn_headers = ["方向", "模态", "F1 / τ", "周期 (s)", "阻尼比 ζ", "t2 (s)", "特征根 λ", "飞行品质等级", "来源"]
        dyn_rows: list[list[str]] = []
        for mkey in ("short_period", "phugoid", "roll", "spiral", "dutch_roll"):
            m = _as_dict(dyn_modes.get(mkey))
            if not m:
                continue
            dir_cn = "纵向" if m.get("direction") == "longitudinal" else "横航向"
            fd = float(m.get("frequency_damped_hz") or 0.0)
            tau = m.get("time_constant_s")
            ft = f"F1={fd:.3f} Hz" if fd > 1e-5 else (f"τ={float(tau):.3f} s" if tau is not None else "—")
            per = _num(m.get("period_s"), 2) if m.get("period_s") is not None else "—"
            t2 = _num(m.get("t2_s"), 2) if m.get("t2_s") is not None else "—"
            eigs = m.get("eigenvalues") or []
            if len(eigs) == 2 and abs(float(eigs[0].get("im", 0.0))) > 1e-4:
                eig_str = f"{float(eigs[0]['re']):+.3f}±{abs(float(eigs[0]['im'])):.3f}j"
            elif eigs:
                eig_str = f"{float(eigs[0]['re']):+.3f}"
            else:
                eig_str = "—"
            src = "VSPAERO" if m.get("source") == "vspaero" else "快速近似"
            dyn_rows.append([
                dir_cn,
                str(m.get("label") or mkey),
                ft,
                per,
                _num(m.get("damping_ratio"), 3),
                t2,
                eig_str,
                str(m.get("mil_level") or "—"),
                src,
            ])
        if dyn_rows:
            stability_blocks.append(("caption", "表 5-7 动稳定性五模态分析与 MIL-F-8785C 飞行品质评估"))
            stability_blocks.append(("table", dyn_headers, dyn_rows))
        stability_blocks.append((
            "para",
            f"三轴操纵效率估算：升降舵效率 {_num(dyn_deriv.get('elevator_efficiency'), 3)} deg/deg，"
            f"副翼滚转效率 {_num(dyn_deriv.get('aileron_efficiency'), 3)} deg/s/deg，"
            f"方向舵偏航效率 {_num(dyn_deriv.get('rudder_efficiency'), 3)} deg/s/deg。",
            10.5, "justify", SONG, False))
        for w_item in (dyn.get("warnings") or [])[:4]:
            stability_blocks.append(("bullet", str(w_item), 9.5, "left", SONG, False))
        if figures.get("fig_dyn_poles"):
            stability_blocks.append(("image", figures["fig_dyn_poles"], "图 5-1  飞行器动稳定性 s 平面特征根分布图"))
        if figures.get("fig_dyn_response"):
            stability_blocks.append(("image", figures["fig_dyn_response"], "图 5-2  受迫扰动时间响应曲线"))
    blocks["{%STABILITY%}"] = stability_blocks

    # 6 优化
    optimization_blocks: list[tuple] = []
    ga_meta = _as_dict(optimization.get("ga")) or _as_dict(data.get("ga"))
    is_ga = bool(ga_meta.get("history")) or str(
        optimization.get("method", "")).startswith("遗传算法")
    if optimization:
        if is_ga:
            gene_keys = list((ga_meta.get("bounds") or {}).keys())
            gene_labels = {
                "wing_area_m2": "机翼面积", "aspect_ratio": "展弦比", "taper_ratio": "梢根比",
                "sweep_deg": "后掠角", "dihedral_deg": "上反角", "tail_scale": "尾翼比例",
                "tail_dihedral_deg": "V 尾上反角", "twist_deg": "翼尖扭转角", "winglet_scale": "翼梢小翼比例",
                "canard_area_scale": "鸭翼面积比例", "canard_incidence_deg": "鸭翼安装角",
                "tandem_rear_scale": "串列后翼比例", "tandem_decalage_deg": "串列翼安装角差",
            }
            vars_desc = "、".join(gene_labels.get(k, k) for k in gene_keys) if gene_keys else "机翼面积、展弦比、梢根比、后掠角等关键总体参数"
            optimization_blocks.append((
                "para",
                f"采用构型自适应遗传算法（GA）对{vars_desc}"
                "进行联合寻优；每个个体均通过 OpenVSP 参数化建模 + VSPAERO 极曲线并融合全机粘性"
                "部件寄生阻力 CD0 评估巡航升阻比，同时施加翼展、失速、静稳定、巡航配平与航向尾容约束。"
                "基线/最优方案对比见表 7，变量边界与最优基因见表 8，每代收敛历史见表 9、图 4。",
                10.5, "justify", SONG, False))
            optimization_blocks.append(("table", *_optimization_table(optimization)))
            if ga_meta.get("bounds"):
                optimization_blocks.append(("caption", "表 8  GA 变量边界与最优基因"))
                optimization_blocks.append(("table", *_ga_bounds_table(ga_meta)))
            if ga_meta.get("history"):
                optimization_blocks.append(("caption", "表 9  GA 每代收敛历史"))
                optimization_blocks.append(
                    ("table", *_ga_history_table(ga_meta.get("history"))))
            if figures.get("fig_ga_convergence"):
                optimization_blocks.append((
                    "image", figures["fig_ga_convergence"], "图 4  GA 收敛曲线"))
            pareto_front = ga_meta.get("pareto_front") or []
            if isinstance(pareto_front, list) and pareto_front:
                p_rows = [
                    [
                        item.get("index"),
                        _num(item.get("cruise_ld"), 2),
                        _num(item.get("area_m2"), 3),
                        _num(item.get("span_m"), 3),
                        _num(item.get("aspect_ratio"), 2),
                        "可行" if item.get("feasible") else "超限",
                    ]
                    for item in pareto_front[:8] if isinstance(item, dict)
                ]
                if p_rows:
                    optimization_blocks.append(("caption", "表 9-1 GA 非支配帕累托前沿（巡航 L/D vs 机翼紧凑度）"))
                    optimization_blocks.append(("table", ["评估#", "巡航 L/D", "翼面积(m²)", "翼展(m)", "展弦比", "约束状态"], p_rows))
            eval_count = ga_meta.get("evaluation_count")
            elapsed = ga_meta.get("elapsed_s")
            if eval_count is not None or elapsed is not None:
                optimization_blocks.append((
                    "para",
                    f"GA 共评估 {eval_count if eval_count is not None else '—'} 次、"
                    f"耗时约 {_num(elapsed, 1)} s；种群 "
                    f"{ga_meta.get('population', '—')}、代数 "
                    f"{ga_meta.get('generations_run', ga_meta.get('generations', '—'))}。",
                    10.5, "justify", SONG, False))
        else:
            optimization_blocks.append((
                "para",
                "以第一轮 VSPAERO 极曲线标定的零升阻力与 Oswald 效率为代理模型，"
                "在翼展限制与失速约束内对翼面积/展弦比进行解析网格搜索，结果见表 7。",
                10.5, "justify", SONG, False))
            optimization_blocks.append(("table", *_optimization_table(optimization)))
            if optimization.get("rebuilt") or optimization.get("rebuild_performed"):
                optimization_blocks.append((
                    "para", "解析优化方案相对基准方案改善超过阈值，已按优化参数重建几何并复算。",
                    10.5, "justify", SONG, False))
            elif optimization.get("rebuild"):
                optimization_blocks.append((
                    "para", "解析优化发现超过阈值的改进空间，但本次未启用自动重建复算，保留原设计方案（可启用 rebuild_on_optimize 执行复算）。",
                    10.5, "justify", SONG, False))
            else:
                optimization_blocks.append((
                    "para", "当前几何参数已处于较优区域，解析优化未发现超过阈值的改进空间，"
                            "保留原设计方案。", 10.5, "justify", SONG, False))
    else:
        optimization_blocks.append(("para", "本次运行未执行解析优化。", 10.5, "justify", SONG, False))
    stability_iterations = data.get("stability_iterations") or []
    if isinstance(stability_iterations, list) and stability_iterations:
        optimization_blocks.append(("caption", "表 10-1 静稳定多轮检查与复算"))
        optimization_blocks.append(("table", *_stability_iterations_table(stability_iterations)))
    iterations = data.get("design_iterations") or []
    if isinstance(iterations, list) and iterations:
        optimization_blocks.append(("caption", "表 10-2 准则驱动设计迭代与 VSPAERO 复算"))
        optimization_blocks.append(("table", *_design_iterations_table(iterations)))
    blocks["{%OPTIMIZATION%}"] = optimization_blocks

    # 7 结论（严格受 design_decision 与实算数据门控，禁止无数据/不可行时硬写“合理”）
    feas_status = str(decision.get("feasibility_status") or "") if decision else ""
    conclusions: list[str] = [
        f"完成 {mtow} kg 级{design.get('configuration_label', '')}无人机的参数化设计与气动分析。",
        f"机翼面积 {_num(data.get('geometry', {}).get('sizing', {}).get('area_m2'), 3)} m²，"
        f"翼展 {_num(data.get('geometry', {}).get('wing', {}).get('span_m'), 2)} m，"
        f"展弦比 {_num(data.get('geometry', {}).get('sizing', {}).get('aspect_ratio'), 2)}。",
    ]
    if aero.get("ld_max") is not None:
        if feas_status.startswith("infeasible"):
            aero_verdict = "但存在显式硬约束未满足（详见可靠设计状态与未通过准则表），需按诊断建议进一步迭代修正。"
        elif feas_status == "unknown":
            aero_verdict = "当前部分关键指标或硬约束缺乏完整证据，结论仅供概念级诊断参考。"
        else:
            aero_verdict = "气动升阻特性与升力线斜率处于常规物理范围。"
        conclusions.append(f"最大升阻比 (L/D)max={_num(aero.get('ld_max'), 2)}，{aero_verdict}")
    else:
        conclusions.append("本次运行未获得有效 VSPAERO 极曲线结果，气动特性需重新计算验证。")
    if _is_number(static_margin):
        conclusions.append(
            f"静稳定裕度 SM={_num(float(static_margin) * 100.0, 2)}% MAC，"
            f"焦点位于 Xnp={_num(stability.get('neutral_point_m'), 3)} m。")
    if cruise.get("ld_cruise") is not None:
        visc_tail = (
            f"（含全机粘性阻力估算巡航 L/D≈{_num(cruise.get('ld_cruise_viscous_est'), 2)}"
            + (f"、需用功率约 {_num(cruise.get('power_required_viscous_kw'), 2)} kW" if cruise.get("power_required_viscous_kw") is not None else "")
            + "）"
            if cruise.get("ld_cruise_viscous_est") is not None else ""
        )
        conclusions.append(
            f"巡航状态无粘 L/D={_num(cruise.get('ld_cruise'), 2)}，"
            f"理论需用功率约 {_num(cruise.get('power_required_kw'), 2)} kW{visc_tail}。")
    if ga_meta.get("history"):
        baseline_meta = _as_dict(optimization.get("baseline"))
        best_meta = _as_dict(optimization.get("best"))
        obj_code = str(ga_meta.get("objective") or optimization.get("objective") or "max_ld")
        obj_label = str(ga_meta.get("objective_label") or {
            "max_ld": "巡航升阻比",
            "max_endurance": "续航因子 CL^1.5/CD",
            "max_climb": "爬升综合因子",
            "max_cl": "最大升力系数",
            "min_cd": "巡航阻力系数",
        }.get(obj_code, obj_code))
        base_ld = baseline_meta.get("cruise_ld", baseline_meta.get("ld_cruise"))
        best_ld = best_meta.get("cruise_ld", best_meta.get("ld_cruise"))
        base_obj = baseline_meta.get("objective_value") if obj_code != "max_ld" else base_ld
        best_obj = best_meta.get("objective_value") if obj_code != "max_ld" else best_ld
        if _is_number(base_obj) and _is_number(best_obj):
            if float(best_obj) > float(base_obj) + 1e-6:
                trend = "提升至"
            elif float(best_obj) < float(base_obj) - 1e-6:
                trend = "调整为（低于基线）"
            else:
                trend = "保持在"
            conclusions.append(
                f"遗传算法经过 {len(ga_meta.get('history') or [])} 代、"
                f"{ga_meta.get('evaluation_count', '—')} 次真实 VSPAERO 评估，"
                f"目标「{obj_label}」由基线 {_num(base_obj, 3)} {trend}最优 {_num(best_obj, 3)}"
                + (f"（巡航 L/D: {_num(base_ld, 2)} → {_num(best_ld, 2)}）。"
                   if obj_code != "max_ld" and _is_number(base_ld) and _is_number(best_ld) else "。"))
        else:
            conclusions.append(
                f"遗传算法经过 {len(ga_meta.get('history') or [])} 代、"
                f"{ga_meta.get('evaluation_count', '—')} 次真实 VSPAERO 评估（目标：{obj_label}）。")
    conclusions.extend([
        "建议后续结合结构质量分布细化重心包线，并开展纵向/横航向操纵性与配平计算。",
        "VSPAERO 结果基于 VLM 薄面假设，未计入粘性分离与复杂干涉，工程应用前需与 CFD/风洞数据校核。",
    ])
    blocks["{%CONCLUSIONS%}"] = [("bullet", item, 10.5, "left", SONG, False)
                                  for item in conclusions]

    # 附录
    blocks["{%FILES%}"] = [("table", *_files_table(files))] if files else [
        ("para", "本次运行未记录输出文件清单。", 10.5, "justify", SONG, False)]
    limitations = data.get("limitations") or [
        ("气动分析采用 VSPAERO VLM 薄面方法，机身按厚体处理、不参与升力面计算；"
         if has_fuselage else "气动分析采用 VSPAERO VLM 薄面方法（无独立机身飞翼构型）；"),
        "未考虑螺旋桨滑流、粘性分离与结构弹性影响；",
        "质量分解与重心位置为工程估算，需结构/重量专业复核。",
    ]
    blocks["{%LIMITATIONS%}"] = [("bullet", str(item), 10.5, "left", SONG, False)
                                  for item in limitations]
    return blocks


# --------------------------------------------------------------------------- #
# 模板填充
# --------------------------------------------------------------------------- #
def _replace_placeholder_text(doc: Document, key: str, value: str) -> int:
    """把简单文本占位符替换为 value（返回替换次数）。"""
    count = 0
    for paragraph in list(doc.paragraphs):
        if key not in paragraph.text:
            continue
        full_text = paragraph.text.replace(key, value)
        for run in list(paragraph.runs):
            run.text = ""
        if paragraph.runs:
            paragraph.runs[0].text = full_text
        else:
            paragraph.add_run(full_text)
        count += 1
    return count


def _apply_block(doc: Document, paragraph: Paragraph, block: tuple) -> None:
    kind = block[0]
    if kind == "para":
        _, text, size, align, east, bold = block
        alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER,
                     "left": WD_ALIGN_PARAGRAPH.LEFT,
                     "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}.get(align,
                                                                WD_ALIGN_PARAGRAPH.JUSTIFY)
        insert_paragraph_before(doc, paragraph, str(text), size=size, bold=bold,
                                east=east, align=alignment)
    elif kind == "bullet":
        _, text, size, _align, east, _bold = block
        created = insert_paragraph_before(doc, paragraph, "• " + str(text), size=size,
                                          east=east, align=WD_ALIGN_PARAGRAPH.JUSTIFY,
                                          first_line_indent=False)
        created.paragraph_format.left_indent = Pt(size)
    elif kind == "caption":
        insert_caption(doc, paragraph, str(block[1]))
    elif kind == "table":
        _, headers, rows = block[0], block[1], block[2]
        widths = block[3] if len(block) > 3 else None
        add_table_block(doc, paragraph, headers, rows, widths=widths)
    elif kind == "image":
        _, image_path, caption = block
        if insert_picture(doc, paragraph, image_path):
            insert_caption(doc, paragraph, caption)
    else:  # pragma: no cover
        raise ValueError(f"未知内容块类型: {kind}")


def _save_docx_safely(doc: Document, output_path: Path, logger: Any = None) -> Path:
    """原子保存 Word 报告；若原文件被 Word 占用导致 PermissionError，回退到带时间戳的新文件名。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.parent / f".{output_path.stem}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp.docx"
    try:
        doc.save(str(tmp_path))
        try:
            os.replace(tmp_path, output_path)
            return output_path
        except PermissionError:
            stamp = time.strftime("%H%M%S")
            fallback = output_path.parent / f"{output_path.stem}_{stamp}.docx"
            idx = 1
            while fallback.exists():
                fallback = output_path.parent / f"{output_path.stem}_{stamp}_{idx}.docx"
                idx += 1
            os.replace(tmp_path, fallback)
            if logger is not None:
                logger.warn(f"报告文件被占用（可能已在 Word 中打开），已改存为: {fallback.name}")
            return fallback
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _fill_template(template_path: Path, output_path: Path,
                   data: dict[str, Any], blocks: dict[str, list[tuple]],
                   logger: Any = None) -> Path | None:
    """按占位符填充模板；成功返回实际保存路径，失败返回 None。"""
    try:
        doc = Document(str(template_path))
    except Exception as exc:
        if logger is not None:
            logger.warn(f"打开报告模板失败: {exc}")
        return None
    title = str(data.get("title") or "")
    setup_page(doc, header_text=title)
    date_text = datetime.now().strftime("%Y 年 %m 月 %d 日")
    # 先替换简单文本占位符
    vsp_ver_raw = str(_as_dict(data.get("geometry")).get("openvsp_version") or "OpenVSP 3.51.3").strip()
    tool_banner = vsp_ver_raw if "VSPAERO" in vsp_ver_raw else f"{vsp_ver_raw} + VSPAERO"
    for key, value in (("{%DATE%}", date_text), ("{%MODEL%}", tool_banner),
                       ("{%TITLE_SHORT%}", title)):
        _replace_placeholder_text(doc, key, value)
    # 再处理内容块
    for key, block_list in blocks.items():
        target = None
        for paragraph in doc.paragraphs:
            if key in paragraph.text:
                target = paragraph
                break
        if target is None:
            continue
        for block in block_list:
            _apply_block(doc, target, block)
        parent = target._p.getparent()
        if parent is not None:
            parent.remove(target._p)
    # 仅剥离残留占位符标记本身，不误删同段其他正文内容
    placeholder_re = re.compile(r"\{%[A-Z0-9_]+%\}")
    for paragraph in list(doc.paragraphs):
        if "{%" in paragraph.text and "%}" in paragraph.text:
            cleaned = placeholder_re.sub("", paragraph.text)
            if cleaned != paragraph.text:
                for run in list(paragraph.runs):
                    run.text = ""
                if paragraph.runs:
                    paragraph.runs[0].text = cleaned
    return _save_docx_safely(doc, output_path, logger=logger)


def _build_from_scratch(output_path: Path, data: dict[str, Any],
                        blocks: dict[str, list[tuple]], logger: Any = None) -> Path:
    """模板缺失时的降级路径：按同样样式从头生成文档。"""
    doc = Document()
    title = str(data.get("title") or data.get("design", {}).get("name") or "设计报告")
    setup_page(doc, header_text=title)
    for _ in range(3):
        doc.add_paragraph()
    cover_title = doc.add_paragraph()
    cover_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(cover_title.add_run(title), size=26, east=HEI, bold=True)
    cover_subtitle = doc.add_paragraph()
    cover_subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(cover_subtitle.add_run("气动设计分析报告"), size=20, east=HEI, bold=True)
    for _ in range(6):
        doc.add_paragraph()
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    vsp_ver_raw = str(_as_dict(data.get("geometry")).get("openvsp_version") or "OpenVSP 3.51.3").strip()
    tool_banner = vsp_ver_raw if "VSPAERO" in vsp_ver_raw else f"{vsp_ver_raw} + VSPAERO"
    set_font(meta.add_run(f"设计工具：{tool_banner}\n"
                          f"报告日期：{datetime.now().strftime('%Y 年 %m 月 %d 日')}"),
             size=11, east=SONG)
    doc.add_page_break()

    sections = [
        ("1  设计任务与要求", "{%REQUIREMENTS%}"),
        ("2  设计方案与几何参数", "{%PARAMS%}"),
        ("3  气动计算方法", "{%ANALYSIS_SETUP%}"),
        ("4  气动特性计算结果", "{%RESULTS%}"),
        ("5  稳定性与操纵性", "{%STABILITY%}"),
        ("6  优化与迭代", "{%OPTIMIZATION%}"),
        ("7  结论与建议", "{%CONCLUSIONS%}"),
        ("附录  输出文件清单与已知限制", "{%FILES%}"),
    ]
    for heading_text, key in sections:
        paragraph = doc.add_paragraph()
        try:
            paragraph.style = doc.styles["Heading 1"]
        except KeyError:
            pass
        set_font(paragraph.add_run(heading_text), size=15, east=HEI, bold=True,
                 color=(0, 0, 0))
        for block in blocks.get(key, []):
            _append_block_at_end(doc, block)
    if blocks.get("{%LIMITATIONS%}"):
        caption = doc.add_paragraph()
        set_font(caption.add_run("已知限制"), size=11.5, east=HEI, bold=True)
        for block in blocks["{%LIMITATIONS%}"]:
            _append_block_at_end(doc, block)
    return _save_docx_safely(doc, output_path, logger=logger)


def _append_block_at_end(doc: Document, block: tuple) -> None:
    kind = block[0]
    if kind == "para":
        _, text, size, align, east, bold = block
        paragraph = doc.add_paragraph()
        paragraph.alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER,
                               "left": WD_ALIGN_PARAGRAPH.LEFT,
                               "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}.get(
                                   align, WD_ALIGN_PARAGRAPH.JUSTIFY)
        set_font(paragraph.add_run(str(text)), size=size, east=east, bold=bold)
    elif kind == "bullet":
        _, text, size, _align, east, _bold = block
        paragraph = doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        set_font(paragraph.add_run("• " + str(text)), size=size, east=east)
    elif kind == "caption":
        paragraph = doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_font(paragraph.add_run(str(block[1])), size=9, east=HEI, bold=True)
    elif kind == "table":
        _, headers, rows = block[0], block[1], block[2]
        widths = block[3] if len(block) > 3 else None
        placeholder = doc.add_paragraph()
        add_table_block(doc, placeholder, headers, rows, widths=widths)
        placeholder._p.getparent().remove(placeholder._p)
    elif kind == "image":
        _, image_path, caption = block
        paragraph = doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        try:
            paragraph.add_run().add_picture(str(image_path), width=Cm(15.0))
            caption_paragraph = doc.add_paragraph()
            caption_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            set_font(caption_paragraph.add_run(str(caption)), size=9, east=HEI, bold=True)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 公开入口
# --------------------------------------------------------------------------- #
def _resolve_output_path(output_dir: Any = None, report_path: Any = None,
                         output_path: Any = None,
                         title: str = "") -> Path:
    if report_path:
        return Path(report_path)
    if output_path:
        return Path(output_path)
    folder = Path(output_dir) if output_dir else Path.cwd() / "outputs"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return folder / f"design_report_{timestamp}.docx"


def generate_report(output_dir: Any = None, template: Any = None,
                    title: str | None = None, spec: Any = None,
                    geometry: Any = None, metrics: dict[str, Any] | None = None,
                    logger: Any = None, bridge: Any = None, *,
                    result: dict[str, Any] | None = None,
                    reference: dict[str, Any] | None = None,
                    report_path: Any = None, output_path: Any = None,
                    data: dict[str, Any] | None = None) -> str:
    """生成中文设计报告 docx，返回文件路径。

    参数全部可选，兼容多种调用方式（designer 内部 / MCP 服务器）：

    - ``output_dir``：输出目录（默认报告名 ``design_report_<时间戳>.docx``）
    - ``report_path`` / ``output_path``：显式输出文件路径（优先）
    - ``template``：模板 docx 路径（缺省用内置模板）
    - ``spec``：DesignSpec 或其 dict（需求）
    - ``metrics``：designer 指标 dict
    - ``result``：VSPAERO 结果 dict（含 rows/summary/stability/files/...）
    - ``geometry``：几何 dict 或部件列表
    """
    if title:
        data = dict(data or {})
        data["title"] = title
    normalized = normalize_data(result=result, metrics=metrics, spec=spec,
                                geometry=geometry, reference=reference, data=data)
    if title:
        normalized["title"] = title
    elif not normalized.get("title"):
        normalized["title"] = str(normalized.get("design", {}).get("name")
                                  or "无人机气动设计分析报告")

    output = _resolve_output_path(output_dir=output_dir, report_path=report_path,
                                  output_path=output_path,
                                  title=str(normalized["title"]))
    output.parent.mkdir(parents=True, exist_ok=True)
    figures_dir = output.parent / "figures"
    figures = generate_figures(normalized.get("polar_rows", []), figures_dir, logger=logger)
    # GA 收敛曲线（task=ga 时 metrics["optimization"]["ga"]["history"] 存在）
    optimization_meta = _as_dict(normalized.get("optimization"))
    ga_meta = _as_dict(optimization_meta.get("ga")) or _as_dict(normalized.get("ga"))
    if ga_meta.get("history"):
        figures.update(generate_ga_convergence_figure(
            ga_meta.get("history"), figures_dir, logger=logger))
    dyn_meta = _as_dict(normalized.get("dynamic_stability"))
    if dyn_meta.get("ok") and dyn_meta.get("modes"):
        try:
            from .dynamic_stability import generate_dynamics_figures
            figures.update(generate_dynamics_figures(dyn_meta, figures_dir, logger=logger))
        except Exception as exc:
            if logger is not None:
                logger.warn(f"生成动稳定性插图失败（忽略）: {exc}")
    blocks = build_blocks(normalized, figures, logger=logger)

    if template and Path(str(template)).is_file():
        saved = _fill_template(Path(str(template)), output, normalized, blocks, logger=logger)
        if saved is not None:
            return str(saved)
        if logger is not None:
            logger.warn("模板填充失败，改用从头生成报告")
    if logger is not None:
        logger.warn("未找到可用的报告模板，按内置样式从头生成")
    saved = _build_from_scratch(output, normalized, blocks, logger=logger)
    return str(saved)


# 兼容别名：MCP 服务器按顺序尝试以下名称
def build_report(**kwargs: Any) -> str:
    return generate_report(**kwargs)


def create_report(**kwargs: Any) -> str:
    return generate_report(**kwargs)


def write_report(**kwargs: Any) -> str:
    return generate_report(**kwargs)
