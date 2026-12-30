"""生成“上传案例”示例：examples/case_demo/baseline_case.vsp3。

优先从 ``outputs/offline_demo/design_model.vsp3`` 复制（离线设计 E2E 已生成）；
若不存在则用 Designer 现场构建一个 50 kg 级常规尾翼基线模型。

运行::

    python examples/make_sample_case.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parent.parent
CASE_DIR = Path(__file__).resolve().parent / "case_demo"
CASE_PATH = CASE_DIR / "baseline_case.vsp3"
SOURCE_CANDIDATES = (
    # 优先使用 GA 优化后的模型：其 S/AR/taper/sweep 与默认 sizing 有区分度，
    # 便于演示“案例参数被吸收”
    AI_ROOT / "outputs" / "ga_demo" / "ga_optimized.vsp3",
    AI_ROOT / "outputs" / "offline_demo" / "design_model.vsp3",
)


def copy_existing_case() -> bool:
    for source in SOURCE_CANDIDATES:
        if source.is_file():
            CASE_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, CASE_PATH)
            print(f"已从 {source} 生成案例: {CASE_PATH}")
            return True
    return False


def build_case() -> None:
    sys.path.insert(0, str(AI_ROOT))
    from ai_design.config import load_config
    from ai_design.designer import Designer
    from ai_design.logging_util import Logger

    config = load_config(AI_ROOT / "examples" / "offline_config.json", offline=True)
    logger = Logger(echo=False)
    designer = Designer(config, logger)
    designer.parse_requirements()
    designer.build_aircraft(model_name="design_model")
    CASE_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(designer.model_path, CASE_PATH)
    print(f"已构建案例: {CASE_PATH}")


def main() -> None:
    if not copy_existing_case():
        print("未找到已有离线设计模型，现场构建基线案例…")
        build_case()


if __name__ == "__main__":
    main()
