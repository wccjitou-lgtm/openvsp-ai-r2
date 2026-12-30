# -*- coding: utf-8 -*-
"""Create a clean source-only GitHub staging tree for OpenVSP-AI-R2."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

SRC = Path(r"D:\Zcoding\OpenVSP-R2")
DST = Path(r"D:\Zcoding\OpenVSP-AI-R2-repo")

if DST.exists():
    shutil.rmtree(DST)
DST.mkdir(parents=True)


def copy_file(rel: str, dest_rel: str | None = None) -> None:
    src = SRC / rel
    if not src.is_file():
        print("SKIP", rel)
        return
    dst = DST / (dest_rel or rel)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def copy_tree(rel: str, dest_rel: str | None = None,
              include_ext: tuple[str, ...] | None = None,
              exclude_dirs: tuple[str, ...] = ("__pycache__", ".pytest_cache",
                                               "outputs", "_qa", "runs")) -> None:
    src = SRC / rel
    dst = DST / (dest_rel or rel)
    if not src.is_dir():
        print("SKIP tree", rel)
        return
    for p in src.rglob("*"):
        if not p.is_file():
            continue
        if any(part in exclude_dirs for part in p.parts):
            continue
        if include_ext is not None and p.suffix.lower() not in include_ext:
            continue
        target = dst / p.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)


# AI
copy_tree("ai/ai_design", include_ext=(".py",))
copy_tree("ai/tests", include_ext=(".py",))
copy_tree("ai/templates", include_ext=(".docx", ".md"))
copy_file("ai/ai_design_agent.py")
copy_file("ai/requirements.txt")
# MCP
copy_tree("mcp", include_ext=(".py", ".toml", ".md"))
# docs: source markdown/images/json/csv, no generated PDFs/docx/QA
copy_tree("docs", include_ext=(".md", ".json", ".csv", ".png", ".jpg", ".jpeg", ".svg"),
          exclude_dirs=("_qa", "pdf_pages", "__pycache__", ".pytest_cache"))
# examples: only small config/readme; generated runs excluded
copy_tree("examples", include_ext=(".json", ".md"))
# patches
copy_tree("patches", include_ext=(".patch", ".cpp", ".h", ".rc", ".txt", ".md", ".cmake"),
          exclude_dirs=("__pycache__",))
# scripts (source utilities; paths are parameterized by README)
copy_tree("scripts", include_ext=(".py", ".ps1", ".md"), exclude_dirs=("__pycache__",))
# selected validation evidence
copy_tree("validation/layouts", dest_rel="validation/layouts",
          include_ext=(".json", ".png"), exclude_dirs=("runs", "__pycache__"))
copy_tree("validation/reliable_design_v2", dest_rel="validation/reliable_design_v2",
          include_ext=(".json", ".md"), exclude_dirs=("runs", "__pycache__"))
# license from portable package
copy_file("dist/OpenVSP-3.51.3-zh-CN-r2.3/LICENSE", "LICENSE")

# Text sanitization for publishing (source paths / personal paths)
replacements = [
    (r"D:\Zcoding\OpenVSP-R2", "<REPO_ROOT>"),
    (r"D:\Zcoding\OpenVSP-3.51.3-win64", "<OPENVSP_ROOT>"),
    (r"C:\Users\Lenovo", "<USER_HOME>"),
    (r"D:\ProfiliV2", "<PROFILI_INSTALL>"),
]
for ext in (".md", ".py", ".ps1", ".json", ".csv", ".txt", ".toml"):
    for p in DST.rglob("*" + ext):
        try:
            text = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        new = text
        for a, b in replacements:
            new = new.replace(a, b)
        if new != text:
            p.write_text(new, encoding="utf-8")

print("staged", DST)
for p in sorted(DST.iterdir()):
    if p.is_dir():
        n = sum(1 for _ in p.rglob("*") if _.is_file())
        print(" ", p.name, n)
    else:
        print(" ", p.name)
