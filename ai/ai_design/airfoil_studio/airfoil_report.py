# -*- coding: utf-8 -*-
"""翼型设计中文 Word 报告与极线/外形插图生成（零 SciPy 依赖）。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from ..report import HEI, SONG, set_font


def _shade_cell(cell, fill: str = "E7E9EC") -> None:
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def _add_table(doc: Document, headers: list[str], rows: list[list[Any]]) -> None:
    if not rows:
        return
    table = doc.add_table(rows=1, cols=len(headers))
    try:
        table.style = doc.styles["Table Grid"]
    except KeyError:
        table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for idx, h in enumerate(headers):
        cell = table.rows[0].cells[idx]
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_font(p.add_run(str(h)), size=9.0, east=HEI, bold=True)
        _shade_cell(cell)
    for row in rows:
        cells = table.add_row().cells
        for idx, val in enumerate(row):
            p = cells[idx].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            set_font(p.add_run("—" if val is None else str(val)), size=9.0, east=SONG)


def _add_heading(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    set_font(p.add_run(text), size=13.5, east=HEI, bold=True, color=(0x1F, 0x4E, 0x79))


def _add_para(doc: Document, text: str, bold: bool = False) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.line_spacing = 1.35
    set_font(p.add_run(text), size=10.5, east=SONG, bold=bold)


def _fmt(val: Any, digits: int = 4) -> str:
    if val is None:
        return "—"
    try:
        return f"{float(val):.{digits}f}"
    except (TypeError, ValueError):
        return str(val)


def _pct_str(val: Any, digits: int = 2) -> str:
    if val is None:
        return "—"
    try:
        return f"{float(val) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


def generate_airfoil_figures(
    final_coords: list[list[float]],
    final_name: str,
    polar: dict[str, Any],
    figures_dir: Path,
    *,
    baseline_coords: list[list[float]] | None = None,
    baseline_name: str = "基准翼型",
    baseline_polar: dict[str, Any] | None = None,
    ga_history: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    """生成翼型等比例外形对比图、4 联 XFOIL 气动极线图与可选 GA 收敛图。"""
    figures: dict[str, str] = {}
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
    except Exception:
        return figures

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    figures_dir.mkdir(parents=True, exist_ok=True)

    # 图 1：等比例翼型轮廓对比
    if final_coords:
        fig, ax = plt.subplots(figsize=(8.0, 3.1), dpi=160)
        try:
            arr = np.asarray(final_coords, dtype=float)
            max_y = float(np.max(np.abs(arr[:, 1]))) if arr.size else 0.0
            if baseline_coords:
                b_arr = np.asarray(baseline_coords, dtype=float)
                if b_arr.size:
                    max_y = max(max_y, float(np.max(np.abs(b_arr[:, 1]))))
                ax.plot(b_arr[:, 0], b_arr[:, 1], "--", color="#7F8C8D", lw=1.4, label=f"基准：{baseline_name}")
            ax.plot(arr[:, 0], arr[:, 1], "-", color="#0067C0", lw=2.0, label=f"设计：{final_name}")
            ax.fill(arr[:, 0], arr[:, 1], color="#0067C0", alpha=0.10)
            ax.axhline(0.0, color="#BDC3C7", lw=0.7, ls=":")
            ax.set_aspect("equal", adjustable="box")
            ax.set_xlim(-0.04, 1.04)
            ymax = max(0.14, max_y * 1.65)
            ax.set_ylim(-ymax, ymax)
            ax.set_xlabel("x / c")
            ax.set_ylabel("y / c")
            ax.set_title(f"翼型几何剖面对比（等比例，{final_name}）")
            ax.grid(True, alpha=0.3)
            ax.legend(loc="upper right", fontsize=8.5)
            fig.tight_layout()
            p_geom = figures_dir / "airfoil_geometry.png"
            fig.savefig(p_geom, dpi=160)
            figures["geometry"] = str(p_geom)
        finally:
            plt.close(fig)

    # 图 2：4 联 XFOIL 气动极线
    alpha = polar.get("alpha") or []
    if len(alpha) >= 2:
        fig, axes = plt.subplots(2, 2, figsize=(8.8, 6.4), dpi=160)
        try:
            panels = [
                (axes[0, 0], "alpha", "cl", "迎角 α (°)", "升力系数 CL", "CL - α 升力曲线"),
                (axes[0, 1], "alpha", "cd", "迎角 α (°)", "阻力系数 CD", "CD - α 阻力曲线"),
                (axes[1, 0], "alpha", "ld", "迎角 α (°)", "升阻比 CL/CD", "L/D - α 升阻比曲线"),
                (axes[1, 1], "alpha", "cm", "迎角 α (°)", "俯仰力矩系数 Cm", "Cm - α 俯仰力矩曲线"),
            ]
            b_pol = baseline_polar or {}
            has_base = len(b_pol.get("alpha") or []) >= 2
            for ax, kx, ky, xl, yl, title in panels:
                if has_base:
                    ax.plot(b_pol[kx], b_pol[ky], "--o", color="#95A5A6", ms=3.0, lw=1.2, label=f"基准({baseline_name})")
                ax.plot(polar[kx], polar[ky], "-o", color="#0067C0", ms=3.6, lw=1.8, label=final_name)
                ax.set_xlabel(xl, fontsize=9)
                ax.set_ylabel(yl, fontsize=9)
                ax.set_title(title, fontsize=10)
                ax.grid(True, alpha=0.3)
                if has_base:
                    ax.legend(fontsize=7.5)
            fig.tight_layout()
            p_pol = figures_dir / "airfoil_polars.png"
            fig.savefig(p_pol, dpi=160)
            figures["polars"] = str(p_pol)
        finally:
            plt.close(fig)

    # 图 3：PARSEC GA 收敛曲线（如有）
    valid_hist = [h for h in (ga_history or []) if h.get("best_fitness") is not None]
    if len(valid_hist) >= 2:
        fig, ax = plt.subplots(figsize=(7.2, 3.6), dpi=160)
        try:
            gens = [h["gen"] for h in valid_hist]
            fits = [h["best_fitness"] for h in valid_hist]
            ax.plot(gens, fits, "-s", color="#0067C0", lw=2.0, ms=5.0)
            ax.set_xlabel("优化代数 (Generation)")
            ax.set_ylabel("综合适应度 (Fitness)")
            ax.set_title("PARSEC-10 遗传算法 XFOIL 收敛曲线")
            ax.grid(True, alpha=0.3)
            fig.tight_layout()
            p_ga = figures_dir / "airfoil_ga_convergence.png"
            fig.savefig(p_ga, dpi=160)
            figures["ga"] = str(p_ga)
        finally:
            plt.close(fig)

    return figures


def generate_airfoil_report(
    output_path: str | Path,
    payload: dict[str, Any],
    *,
    title: str | None = None,
) -> str:
    """生成翼型设计分析中文 Word 报告（.docx）。"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    for sec in doc.sections:
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.4)
        sec.top_margin = sec.bottom_margin = Cm(2.2)

    af_name = str(payload.get("name") or "Airfoil")
    mode = str(payload.get("mode") or "analyze")
    mode_label = {
        "analyze": "翼型 XFOIL 气动分析",
        "modify": "翼型几何修型与性能复核",
        "optimize": "PARSEC-10 遗传算法翼型优化",
        "library_search": "UIUC 翼型库智能选型与验证",
    }.get(mode, "翼型 AI 设计分析")

    # 封面标题
    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(p_title.add_run(title or f"{af_name} 翼型设计分析报告"), size=20.0, east=HEI, bold=True)
    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(
        p_sub.add_run(
            f"任务模式：{mode_label} ｜ 求解器：XFOIL 6.99 + OpenVSP 3.51.3 ｜ "
            f"日期：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
        ),
        size=9.5, east=SONG, color=(0x55, 0x55, 0x55),
    )

    # 1. 任务说明与计算工况
    _add_heading(doc, "1  设计需求与计算工况")
    if payload.get("prompt"):
        _add_para(doc, f"用户需求：{payload['prompt']}")
    cond = payload.get("conditions") or {}
    _add_table(
        doc,
        ["参数", "数值", "单位"],
        [
            ["翼型名称", af_name, "—"],
            ["雷诺数 Re", f"{float(cond['reynolds']):.3g}" if cond.get("reynolds") is not None else "—", "—"],
            ["马赫数 Ma", _fmt(cond.get("mach", 0.0), 3), "—"],
            ["转捩参数 Ncrit", _fmt(cond.get("ncrit", 9.0), 1), "—"],
            ["迎角扫描范围", f"{_fmt(cond.get('alpha_start', -4.0), 1)} ~ {_fmt(cond.get('alpha_end', 14.0), 1)}（步长 {_fmt(cond.get('alpha_step', 1.0), 2)}）", "°"],
            ["设计迎角 α_design（请求）", _fmt(cond.get("design_alpha", 4.0), 2), "°"],
        ],
    )

    # 2. 几何属性与对比
    _add_heading(doc, "2  翼型几何特性")
    props = payload.get("props") or {}
    b_props = payload.get("baseline_props") or {}
    geom_rows = [
        ["最大相对厚度 t/c", _pct_str(props.get("max_thickness"), 2),
         _pct_str(b_props.get("max_thickness"), 2) if b_props else "—"],
        ["最大厚度位置 x_t/c", _pct_str(props.get("max_thickness_x"), 1),
         _pct_str(b_props.get("max_thickness_x"), 1) if b_props else "—"],
        ["最大相对弯度 f/c", _pct_str(props.get("max_camber"), 2),
         _pct_str(b_props.get("max_camber"), 2) if b_props else "—"],
        ["最大弯度位置 x_f/c", _pct_str(props.get("max_camber_x"), 1),
         _pct_str(b_props.get("max_camber_x"), 1) if b_props else "—"],
        ["前缘半径 r_LE/c", _fmt(props.get("le_radius"), 5),
         _fmt(b_props.get("le_radius"), 5) if b_props else "—"],
        ["后缘缝隙 TE gap/c", _fmt(props.get("te_gap"), 5),
         _fmt(b_props.get("te_gap"), 5) if b_props else "—"],
        ["无量纲剖面面积", _fmt(props.get("area"), 5),
         _fmt(b_props.get("area"), 5) if b_props else "—"],
    ]
    _add_table(doc, ["几何参数", "当前设计翼型", "基准翼型"], geom_rows)

    figures = payload.get("figures") or {}
    if figures.get("geometry") and Path(figures["geometry"]).is_file():
        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.add_run().add_picture(figures["geometry"], width=Cm(15.5))

    # 3. XFOIL 气动性能指标
    _add_heading(doc, "3  XFOIL 粘性气动性能")
    metrics = payload.get("metrics") or {}
    b_metrics = payload.get("baseline_metrics") or {}
    if metrics:
        d_avail = metrics.get("design_point_available")
        d_eff = metrics.get("design_alpha_effective")
        d_req = metrics.get("design_alpha_requested", cond.get("design_alpha"))
        d_src = metrics.get("design_point_source")
        def _dm(val, digits):
            if d_avail is False or val is None:
                return "缺失（未收敛/超范围）"
            return _fmt(val, digits)
        eff_label = "缺失" if d_avail is False else (_fmt(d_eff, 2) if d_eff is not None else _fmt(d_req, 2))
        if d_src == "supplemental_point" and d_avail is not False:
            eff_label += "（单独补算）"
        aero_rows = [
            ["设计迎角 α_design（有效计算）", eff_label, "—", "°"],
            ["最大升阻比 (L/D)max", _fmt(metrics.get("ld_max"), 2),
             _fmt(b_metrics.get("ld_max"), 2) if b_metrics else "—", "—"],
            ["(L/D)max 对应迎角", _fmt(metrics.get("alpha_ldmax"), 2),
             _fmt(b_metrics.get("alpha_ldmax"), 2) if b_metrics else "—", "°"],
            ["设计迎角升阻比 L/D_design", _dm(metrics.get("ld_design"), 2),
             _fmt(b_metrics.get("ld_design"), 2) if b_metrics else "—", "—"],
            ["设计迎角升力系数 CL_design", _dm(metrics.get("cl_design"), 4),
             _fmt(b_metrics.get("cl_design"), 4) if b_metrics else "—", "—"],
            ["设计迎角阻力系数 CD_design", _dm(metrics.get("cd_design"), 5),
             _fmt(b_metrics.get("cd_design"), 5) if b_metrics else "—", "—"],
            ["设计迎角俯仰力矩 Cm_design", _dm(metrics.get("cm_design"), 4),
             _fmt(b_metrics.get("cm_design"), 4) if b_metrics else "—", "—"],
            ["最大升力系数 CLmax", _fmt(metrics.get("cl_max"), 4),
             _fmt(b_metrics.get("cl_max"), 4) if b_metrics else "—", "—"],
            ["CLmax 对应迎角", _fmt(metrics.get("alpha_clmax"), 2),
             _fmt(b_metrics.get("alpha_clmax"), 2) if b_metrics else "—", "°"],
            ["最小阻力系数 CDmin", _fmt(metrics.get("cd_min"), 5),
             _fmt(b_metrics.get("cd_min"), 5) if b_metrics else "—", "—"],
        ]
        _add_table(doc, ["气动指标", "当前设计", "基准对照", "单位"], aero_rows)
    else:
        _add_para(doc, "本次计算未获得有效 XFOIL 极线结果（请检查告警信息）。")

    if figures.get("polars") and Path(figures["polars"]).is_file():
        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.add_run().add_picture(figures["polars"], width=Cm(15.5))

    if payload.get("target_note"):
        _add_para(doc, "最终几何校核：" + payload["target_note"])

    # 4. 库筛选候选或优化过程
    if payload.get("candidates"):
        _add_heading(doc, "4  UIUC 翼型库候选对比")
        c_rows = [
            [
                c.get("name"), c.get("family"),
                _pct_str(c.get("thickness"), 1),
                _pct_str(c.get("camber"), 1),
                _fmt(c.get("ld_max"), 1),
                _fmt(c.get("cl_max"), 3),
                _fmt(c.get("cm_design"), 3),
            ]
            for c in payload["candidates"][:10]
        ]
        _add_table(doc, ["翼型", "家族", "厚度", "弯度", "(L/D)max", "CLmax", "Cm@设计"], c_rows)
    elif payload.get("ga"):
        _add_heading(doc, "4  PARSEC-10 遗传算法优化收敛")
        ga = payload["ga"]
        impr = ga.get("improvement") or {}
        fd_raw = impr.get("fitness_delta")
        fd_str = f"{float(fd_raw):+.3f}" if fd_raw is not None else "—"
        _add_para(
            doc,
            f"共完成 {ga.get('evaluations', 0)} 次几何候选（其中 {ga.get('xfoil_evaluations', 0)} 次有效 XFOIL 求解），"
            f"适应度变化 {fd_str}，"
            f"设计迎角 L/D 变化 {impr.get('ld_pct') if impr.get('ld_pct') is not None else '—'}%，"
            f"CLmax 变化 {impr.get('clmax_pct') if impr.get('clmax_pct') is not None else '—'}%。",
        )
        if figures.get("ga") and Path(figures["ga"]).is_file():
            p_img = doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.add_run().add_picture(figures["ga"], width=Cm(14.0))

    # 5. OpenVSP 联动与产物清单
    _add_heading(doc, "5  OpenVSP 集成与输出文件")
    if payload.get("vsp_note"):
        _add_para(doc, str(payload["vsp_note"]))
    exports = payload.get("exports") or {}
    file_rows = [[k, str(v)] for k, v in exports.items() if v]
    if file_rows:
        _add_table(doc, ["产物类型", "文件路径"], file_rows)

    if payload.get("warnings"):
        _add_heading(doc, "6  提示与已知边界")
        for w in payload["warnings"]:
            _add_para(doc, f"• {w}")

    doc.save(str(out))
    return str(out)


__all__ = ["generate_airfoil_figures", "generate_airfoil_report"]
