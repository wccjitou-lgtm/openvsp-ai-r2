# -*- coding: utf-8 -*-
"""螺旋桨设计中文 Word 报告与性能/几何分布图表生成。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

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


def _add_para(doc: Document, text: str) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.line_spacing = 1.35
    set_font(p.add_run(text), size=10.5, east=SONG)


def _fmt(val: Any, digits: int = 3) -> str:
    if val is None:
        return "—"
    try:
        return f"{float(val):.{digits}f}"
    except (TypeError, ValueError):
        return str(val)


def generate_propeller_figures(
    forward_res: dict[str, Any],
    figures_dir: Path,
    *,
    ga_result: dict[str, Any] | None = None,
) -> dict[str, str]:
    """生成桨叶弦长/扭转/厚度分布图、VSPAERO 周期收敛图与可选 GA 收敛图。"""
    figures: dict[str, str] = {}
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return figures

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    figures_dir.mkdir(parents=True, exist_ok=True)

    geom = forward_res.get("geometry") or {}
    bem_dist = geom.get("bem_distributions") or geom.get("distributions") or {}
    r_vals = bem_dist.get("r_over_R") or bem_dist.get("r_frac") or []
    chord_vals = bem_dist.get("chord_over_R") or bem_dist.get("chord_over_r") or []
    twist_vals = bem_dist.get("twist_deg") or bem_dist.get("beta_deg") or []
    toc_vals = bem_dist.get("thick_over_c") or bem_dist.get("toc") or []

    if len(r_vals) >= 3:
        fig, axes = plt.subplots(1, 3, figsize=(10.5, 3.3), dpi=160)
        try:
            if len(chord_vals) == len(r_vals):
                axes[0].plot(r_vals, chord_vals, "-o", color="#0067C0", lw=1.8, ms=3.5)
                axes[0].set_title("弦长分布 c/R", fontsize=10)
                axes[0].set_xlabel("r / R")
                axes[0].set_ylabel("c / R")
                axes[0].grid(True, alpha=0.3)
            if len(twist_vals) == len(r_vals):
                axes[1].plot(r_vals, twist_vals, "-s", color="#D35400", lw=1.8, ms=3.5)
                axes[1].set_title("桨距扭转分布 β (°)", fontsize=10)
                axes[1].set_xlabel("r / R")
                axes[1].set_ylabel("β (°)")
                axes[1].grid(True, alpha=0.3)
            if len(toc_vals) == len(r_vals):
                axes[2].plot(r_vals, [v * 100.0 for v in toc_vals], "-^", color="#27AE60", lw=1.8, ms=3.5)
                axes[2].set_title("相对厚度分布 t/c (%)", fontsize=10)
                axes[2].set_xlabel("r / R")
                axes[2].set_ylabel("t / c (%)")
                axes[2].grid(True, alpha=0.3)
            fig.tight_layout()
            p_dist = figures_dir / "prop_distributions.png"
            fig.savefig(p_dist, dpi=160)
            figures["distributions"] = str(p_dist)
        finally:
            plt.close(fig)

    # 图 2：VSPAERO 圈次/时间步收敛曲线
    conv = forward_res.get("convergence") or {}
    per_rev = conv.get("per_rev") or []
    if len(per_rev) >= 2:
        revs = [int(r["rev"]) if r.get("rev") is not None else (i + 1) for i, r in enumerate(per_rev)]
        ts = [float(r["thrust_n"]) if r.get("thrust_n") is not None else float("nan") for r in per_rev]
        ps = [float(r["power_w"]) if r.get("power_w") is not None else float("nan") for r in per_rev]
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.8, 3.4), dpi=160)
        try:
            ax1.plot(revs, ts, "-o", color="#0067C0", lw=1.8)
            ax1.set_title("每圈平均推力收敛")
            ax1.set_xlabel("旋转圈数 (Rev)")
            ax1.set_ylabel("推力 T (N)")
            ax1.grid(True, alpha=0.3)
            ax2.plot(revs, ps, "-s", color="#C0392B", lw=1.8)
            ax2.set_title("每圈平均诱导功率收敛")
            ax2.set_xlabel("旋转圈数 (Rev)")
            ax2.set_ylabel("功率 P (W)")
            ax2.grid(True, alpha=0.3)
            fig.tight_layout()
            p_conv = figures_dir / "prop_convergence.png"
            fig.savefig(p_conv, dpi=160)
            figures["convergence"] = str(p_conv)
        finally:
            plt.close(fig)

    # 图 3：GA 优化历史（兼容 generations 与 history 两种键名）
    hist = (ga_result or {}).get("generations") or (ga_result or {}).get("history") or []
    valid_h = [h for h in hist if h.get("best_fitness") is not None]
    if len(valid_h) >= 2:
        fig, ax = plt.subplots(figsize=(7.2, 3.4), dpi=160)
        try:
            ax.plot([h["gen"] for h in valid_h], [h["best_fitness"] for h in valid_h], "-s", color="#0067C0", lw=2.0)
            ax.set_xlabel("进化代数 (Generation)")
            ax.set_ylabel("最优适应度")
            ax.set_title("螺旋桨遗传算法 VSPAERO 优化收敛")
            ax.grid(True, alpha=0.3)
            fig.tight_layout()
            p_ga = figures_dir / "prop_ga_convergence.png"
            fig.savefig(p_ga, dpi=160)
            figures["ga"] = str(p_ga)
        finally:
            plt.close(fig)

    return figures


def generate_propeller_report(
    output_path: str | Path,
    payload: dict[str, Any],
    *,
    title: str | None = None,
) -> str:
    """生成螺旋桨设计分析中文 Word 报告（.docx）。"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    for sec in doc.sections:
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.4)
        sec.top_margin = sec.bottom_margin = Cm(2.2)

    spec = payload.get("spec") or {}
    geom = payload.get("geometry") or {}
    perf = payload.get("performance") or {}
    mode = str(payload.get("mode") or "forward")
    mode_label = {
        "forward": "螺旋桨正向建模与 VSPAERO 非定常分析",
        "inverse": "目标推力/功率反推设计 + VSPAERO 正算校核",
        "ga": "螺旋桨遗传算法 VSPAERO 闭环优化",
    }.get(mode, "螺旋桨 AI 辅助设计")

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(p_title.add_run(title or "螺旋桨气动设计分析报告"), size=20.0, east=HEI, bold=True)
    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    set_font(
        p_sub.add_run(
            f"任务模式：{mode_label} ｜ 引擎：OpenVSP 3.51.3 + VSPAERO 7.2.2 ｜ "
            f"日期：{datetime.now().strftime('%Y-%m-%d %H:%M')}"
        ),
        size=9.5, east=SONG, color=(0x55, 0x55, 0x55),
    )

    # 1. 设计输入与几何参数
    _add_heading(doc, "1  设计需求与桨叶几何参数")
    if payload.get("prompt"):
        _add_para(doc, f"设计需求：{payload['prompt']}")
    adv = spec.get("advanced") or {}
    d_val = float(spec.get("diameter_m") or 0.0)
    p_val = float(spec.get("pitch_m") or 0.0)
    _add_table(
        doc,
        ["参数", "数值", "单位"],
        [
            ["桨型分类", geom.get("prop_type_label") or spec.get("prop_type", "electric"), "—"],
            ["转子构型", "共轴双桨" if spec.get("rotor_config") == "coaxial" else "单桨", "—"],
            ["直径 D", f"{_fmt(d_val, 4)} ({_fmt(d_val / 0.0254, 2)} in)", "m"],
            ["叶片数 B", spec.get("blade_count"), "片"],
            ["几何桨距 P (0.75R)", f"{_fmt(p_val, 4)} ({_fmt(p_val / 0.0254, 2)} in)", "m"],
            ["3/4R 桨距角 β3/4", _fmt(geom.get("beta34_deg"), 2), "°"],
            ["桨叶翼型", geom.get("airfoil_display") or spec.get("airfoil", "auto"), "—"],
            ["设计转速 RPM", _fmt(spec.get("rpm"), 0), "rpm"],
            ["设计海拔", _fmt(spec.get("altitude_m"), 0), "m"],
            ["前进速度 V∞", _fmt(adv.get("vinf_ms", 0.0), 2), "m/s"],
            ["共轴间距", _fmt(spec.get("coaxial_spacing_m"), 3) if spec.get("rotor_config") == "coaxial" else "—", "m"],
        ],
    )

    figures = payload.get("figures") or {}
    if figures.get("distributions") and Path(figures["distributions"]).is_file():
        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.add_run().add_picture(figures["distributions"], width=Cm(15.5))

    # 2. VSPAERO 非定常气动性能
    _add_heading(doc, "2  VSPAERO 非定常旋翼气动性能")
    if payload.get("solver_ok") is False:
        _add_para(doc, "最终复算未通过有效性或周期收敛检查，以下数据仅供诊断。")
    if payload.get("target_note"):
        _add_para(doc, "最终复算：" + payload["target_note"])
    bemt = payload.get("bemt") or {}
    conds = payload.get("conditions") or {}
    eta_v = perf.get("eta_p") if perf.get("eta_p") is not None else perf.get("eta")
    tip_m = perf.get("tip_mach") if perf.get("tip_mach") is not None else conds.get("tip_mach")
    if tip_m is None:
        try:
            import math as _math
            from . import air as _air
            rpm_v = float(perf.get("rpm") if perf.get("rpm") is not None else (spec.get("rpm") or 0.0))
            diam_v = float(perf.get("diameter_m") if perf.get("diameter_m") is not None else d_val)
            alt_v = float(spec.get("altitude_m") if spec.get("altitude_m") is not None else 500.0)
            if rpm_v > 0 and diam_v > 0:
                a_snd = float(_air.atmosphere(alt_v)["sound_speed_ms"])
                tip_m = abs(rpm_v * 2.0 * _math.pi / 60.0) * (0.5 * diam_v) / max(a_snd, 1.0)
        except Exception:
            tip_m = None
    p_est_total = (perf.get("power_est_total_w") or perf.get("power_shaft_est_w")
                   or (bemt.get("power_w") if bemt.get("power_w") else perf.get("power_w")))
    _add_table(
        doc,
        ["性能指标", "VSPAERO VLM 计算值", "BEMT 含型阻预估", "单位"],
        [
            ["总推力 T", _fmt(perf.get("thrust_n"), 3), _fmt(bemt.get("thrust_n"), 3), "N"],
            ["总诱导/轴功率 P", _fmt(perf.get("power_w"), 2), _fmt(bemt.get("power_w"), 2), "W"],
            ["估算真实轴功率（含型阻）", _fmt(p_est_total, 2), _fmt(bemt.get("power_w"), 2), "W"],
            ["扭矩 Q", _fmt(perf.get("torque_nm"), 4), _fmt(bemt.get("torque_nm"), 4), "N·m"],
            ["拉力系数 CT", _fmt(perf.get("ct"), 5), _fmt(bemt.get("ct"), 5), "—"],
            ["功率系数 CP", _fmt(perf.get("cp"), 5), _fmt(bemt.get("cp"), 5), "—"],
            ["悬停品质因数 FOM", _fmt(perf.get("fom"), 4), _fmt(bemt.get("fom"), 4), "—"],
            ["推进效率 η（前飞）", _fmt(eta_v, 4), _fmt(bemt.get("eta_p") or bemt.get("eta"), 4), "—"],
            ["叶尖马赫数 M_tip", _fmt(tip_m, 4), _fmt(bemt.get("tip_mach"), 4), "—"],
            ["盘载荷 T/A", _fmt(perf.get("disk_loading_pa"), 2), _fmt(bemt.get("disk_loading_pa"), 2), "N/m²"],
        ],
    )
    if figures.get("convergence") and Path(figures["convergence"]).is_file():
        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.add_run().add_picture(figures["convergence"], width=Cm(15.0))
    if figures.get("wake_cover") and Path(figures["wake_cover"]).is_file():
        p_img = doc.add_paragraph()
        p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_img.add_run().add_picture(figures["wake_cover"], width=Cm(15.0))
        p_cap = doc.add_paragraph()
        p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        set_font(p_cap.add_run("图  螺旋桨三维旋转载荷着色与 BEMT 螺旋尾迹渲染图（同目录附 MP4/GIF 动画）"), size=9.0, east=HEI, bold=True)

    # 3. 反推或遗传算法优化明细
    inv = payload.get("inverse")
    if isinstance(inv, dict) and inv.get("ok"):
        _add_heading(doc, "3  目标反推设计校核")
        targets = inv.get("targets") or {}
        pred = inv.get("final") or inv.get("predicted") or {}
        inv_evals = inv.get("iterations") if inv.get("iterations") is not None else inv.get("eval_count", "—")
        _add_para(
            doc,
            f"目标推力={targets.get('thrust_n', '—')} N，目标/上限功率={targets.get('power_w', '—')} W（{targets.get('power_op', 'eq')}）；"
            f"反推迭代 {inv_evals} 次，预测推力={_fmt(pred.get('thrust_n'), 3)} N、功率={_fmt(pred.get('power_w'), 2)} W。"
            "反推预测仅用于选取候选方案，验收以第 2 节最终复算为准。",
        )

    ga = payload.get("ga")
    if isinstance(ga, dict) and ga.get("ok"):
        _add_heading(doc, "3  螺旋桨遗传算法优化结果")
        best_blk = ga.get("best") or {}
        best_pred = best_blk.get("full_prediction") or best_blk.get("prediction") or best_blk
        base_blk = (ga.get("base") or {}).get("baseline") or ga.get("baseline") or {}
        ga_evals = ga.get("evaluations") if ga.get("evaluations") is not None else ga.get("eval_count", "—")
        _add_para(
            doc,
            f"优化目标：{ga.get('objective', 'min_power_at_thrust')}；累计真实 VSPAERO 评估 {ga_evals} 次；"
            f"基线推力/功率={_fmt(base_blk.get('thrust_n'), 2)} N / {_fmt(base_blk.get('power_w'), 1)} W，"
            f"最优推力/功率={_fmt(best_pred.get('thrust_n'), 2)} N / {_fmt(best_pred.get('power_w'), 1)} W。",
        )
        if figures.get("ga") and Path(figures["ga"]).is_file():
            p_img = doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.add_run().add_picture(figures["ga"], width=Cm(14.5))

    # 4. OpenVSP 联动与产物清单
    _add_heading(doc, "4  OpenVSP 联动与产物文件")
    if payload.get("mount_note"):
        _add_para(doc, str(payload["mount_note"]))
    exports = payload.get("exports") or {}
    file_rows = [[k, str(v)] for k, v in exports.items() if v]
    if file_rows:
        _add_table(doc, ["产物类型", "文件路径"], file_rows)

    _add_heading(doc, "5  已知建模与计算边界")
    _add_para(doc, "• VSPAERO 非定常旋翼求解采用无粘势流涡格法（VLM），悬停 V∞=0 时功率反映诱导功率；真实轴功率需叠加叶素剖面型阻与低 Re 损失（已同步提供 BEMT 含型阻参考）。")
    for w in payload.get("warnings") or []:
        _add_para(doc, f"• {w}")

    doc.save(str(out))
    return str(out)


__all__ = ["generate_propeller_figures", "generate_propeller_report"]
