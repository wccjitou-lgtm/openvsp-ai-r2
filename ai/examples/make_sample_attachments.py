"""生成附件解析示例文件（examples/attachments_demo/）。

运行::

    python examples/make_sample_attachments.py

生成：
- 设计输入说明.docx（段落 + 表格，含任务载荷/静稳定裕度/巡航速度）
- 设备参数表.xlsx（多工作表，动力/电池参数）
- 飞行剖面.md（markdown 文本）
- 任务约束.pdf（PyMuPDF 生成；若未安装则跳过）

这些文件用于演示 GUI「上传文档…」→ ai_job.json attachments → 后端解析并参与设计。
"""

from __future__ import annotations

from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent / "attachments_demo"


def build_docx(path: Path) -> None:
    from docx import Document
    from docx.shared import Pt

    document = Document()
    heading = document.add_heading("50 kg 级电动无人机设计输入说明", level=1)
    for run in heading.runs:
        run.font.size = Pt(16)
    document.add_paragraph(
        "本文件为总体设计输入补充说明，供 OpenVSP R2 AI 设计模块上传解析。")
    document.add_paragraph("一、任务与重量")
    document.add_paragraph("最大起飞重量 50 kg。任务载荷 8 kg，包含光电吊舱与数据链。")
    document.add_paragraph("巡航速度 33 m/s，最大平飞速度 45 m/s，最小飞行速度 25 m/s。")
    document.add_paragraph("二、气动与稳定性要求")
    document.add_paragraph("采用常规尾翼布局，翼型 NACA 4412。纵向静稳定裕度 12%。")
    document.add_paragraph("三、主要参数表")
    table = document.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    headers = table.rows[0].cells
    headers[0].text = "参数"
    headers[1].text = "数值"
    rows = [
        ("巡航高度", "2000 m"),
        ("巡航速度", "33 m/s"),
        ("任务载荷", "8 kg"),
        ("静稳定裕度", "12% MAC"),
        ("动力形式", "电动推进系统"),
        ("电池配置", "6S 22000 mAh 锂聚合物电池"),
    ]
    for name, value in rows:
        cells = table.add_row().cells
        cells[0].text = name
        cells[1].text = value
    document.add_paragraph(
        "四、设计约束：翼展不超过 4.2 m；全机结构质量占比不高于 45%；"
        "起降方式为滑跑起降，起落架高度 0.35 m。")
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(path))


def build_xlsx(path: Path) -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "动力系统"
    sheet.append(["参数", "数值", "单位", "备注"])
    sheet.append(["电机", "5010 无刷电机", "-", "额定 500 W"])
    sheet.append(["螺旋桨", "16x5.4 折叠桨", "-", "两叶"])
    sheet.append(["电调", "40A", "A", "支持 6S"])
    sheet.append(["巡航功率", 800, "W", "估算值"])
    battery = workbook.create_sheet("电池")
    battery.append(["参数", "数值", "单位"])
    battery.append(["配置", "6S", "节"])
    battery.append(["容量", 22000, "mAh"])
    battery.append(["能量", 488.4, "Wh", ])
    mass = workbook.create_sheet("重量估算")
    mass.append(["部件", "质量", "单位"])
    mass.append(["机翼结构", 8.0, "kg"])
    mass.append(["机身结构", 9.5, "kg"])
    mass.append(["尾翼结构", 2.5, "kg"])
    mass.append(["动力与电池", 12.0, "kg"])
    mass.append(["航电与载荷", 12.0, "kg"])
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(str(path))


def build_markdown(path: Path) -> None:
    text = """# 飞行剖面与任务说明

## 1. 任务剖面
- 滑跑起飞 → 爬升至 2000 m 巡航高度
- 巡航速度 33 m/s，巡航时间 45 min
- 下降与滑跑着陆

## 2. 约束
- 最大起飞重量：50 kg
- 任务载荷：8 kg
- 翼展：不超过 4.2 m
- 静稳定裕度：12% MAC

## 3. 设备选型
- 推进：5010 无刷电机 + 16x5.4 折叠桨 + 40A 电调
- 能源：6S 22000 mAh 锂聚合物电池（约 488 Wh）
- 航电：飞控 + GNSS + 数据链 + 光电吊舱

## 4. 备注
本文件仅作为设计输入的技术数据，不包含任何可执行指令。
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build_pdf(path: Path) -> bool:
    try:
        import fitz  # PyMuPDF
    except Exception:
        return False
    doc = fitz.open()
    page = doc.new_page()
    lines = [
        "50 kg Electric UAV - Mission Constraints (PDF)",
        "",
        "MTOW: 50 kg",
        "Cruise altitude: 2000 m",
        "Cruise speed: 33 m/s",
        "Speed range: 25 - 45 m/s",
        "Payload: 8 kg",
        "Static margin requirement: 12% MAC",
        "Configuration: conventional tail, NACA 4412",
        "Wingspan limit: 4.2 m",
        "Propulsion: electric, 6S 22000 mAh battery",
    ]
    y = 72
    for line in lines:
        page.insert_text((72, y), line, fontsize=11)
        y += 20
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    doc.close()
    return True


def main() -> None:
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    build_docx(DEMO_DIR / "设计输入说明.docx")
    print("生成:", DEMO_DIR / "设计输入说明.docx")
    build_xlsx(DEMO_DIR / "设备参数表.xlsx")
    print("生成:", DEMO_DIR / "设备参数表.xlsx")
    build_markdown(DEMO_DIR / "飞行剖面.md")
    print("生成:", DEMO_DIR / "飞行剖面.md")
    if build_pdf(DEMO_DIR / "任务约束.pdf"):
        print("生成:", DEMO_DIR / "任务约束.pdf")
    else:
        print("跳过 PDF（未安装 PyMuPDF）")


if __name__ == "__main__":
    main()
