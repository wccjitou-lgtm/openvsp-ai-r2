# -*- coding: utf-8 -*-
"""OpenVSP AI R2 螺旋桨 3D 旋转与 BEMT 螺旋尾迹动画端到端测试。"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parent.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from ai_design.config import AIConfig
from ai_design.logging_util import Logger
from ai_design.propeller_studio.prop_designer import run_propeller_design


def _verify_preview_bin(bin_path: Path, expected_frames: int) -> None:
    assert bin_path.is_file(), f"缺少二进制帧包: {bin_path}"
    raw = bin_path.read_bytes()
    assert len(raw) >= 12
    n_frames, w, h = struct.unpack("<III", raw[:12])
    assert n_frames == expected_frames
    assert w == 640 and h == 442
    assert len(raw) == 12 + n_frames * w * h * 3


def test_propeller_animation_standalone_single_and_coaxial(tmp_path):
    # 1) 单桨快速动画生成（MP4 + GIF + cover PNG + prop_anim_preview.bin + vsp3）
    out_single = tmp_path / "prop_anim_single"
    cfg_s = AIConfig.from_dict({
        "task": "forward",
        "domain": "propeller",
        "output_dir": str(out_single),
        "mode": "offline",
        "forward_params": {
            "prop_type": "electric",
            "rotor_config": "single",
            "diameter_m": 0.508,
            "blade_count": 4,
            "pitch_m": 0.3048,
            "rpm": 3500.0,
            "altitude_m": 500.0,
            "vinf_ms": 0.0,
            "airfoil": "auto",
            "generate_animation_only": True,
            "shape": {
                "chord_tip": 1.15,
                "precone_deg": 4.0,
                "sweep_tip": 0.05,
                "rake_tip": 0.03,
            },
        },
    })
    cfg_s._finalize()
    res_s = run_propeller_design(cfg_s, Logger(log_file=out_single / "run.log", echo=False))
    assert res_s["ok"] is True
    assert res_s["mode"] == "animation"
    assert Path(res_s["model_path"]).is_file()
    assert Path(res_s["animation_gif_path"]).is_file()
    assert Path(res_s["animation_mp4_path"]).is_file()
    assert Path(res_s["animation_cover_path"]).is_file()
    anim_s = res_s["metrics"]["propeller"]["animation"]
    assert anim_s["source"] == "parametric_bemt"
    assert anim_s["frames_count"] == 36
    _verify_preview_bin(Path(anim_s["preview_bin_path"]), 36)
    saved_s = json.loads((out_single / "result.json").read_text(encoding="utf-8"))
    assert saved_s["animation_mp4_path"] == res_s["animation_mp4_path"]

    # 2) 共轴双桨（前后对转双尾迹）
    out_coax = tmp_path / "prop_anim_coaxial"
    cfg_c = AIConfig.from_dict({
        "task": "forward",
        "domain": "propeller",
        "output_dir": str(out_coax),
        "mode": "offline",
        "forward_params": {
            "prop_type": "electric",
            "rotor_config": "coaxial",
            "coaxial_spacing_m": 0.11,
            "diameter_m": 0.45,
            "blade_count": 3,
            "pitch_m": 0.2286,
            "rpm": 3800.0,
            "altitude_m": 500.0,
            "vinf_ms": 0.0,
            "generate_animation_only": True,
        },
    })
    cfg_c._finalize()
    res_c = run_propeller_design(cfg_c, Logger(log_file=out_coax / "run.log", echo=False))
    assert res_c["ok"] is True
    assert Path(res_c["animation_gif_path"]).is_file()
    assert Path(res_c["animation_mp4_path"]).is_file()
    anim_c = res_c["metrics"]["propeller"]["animation"]
    assert anim_c["frames_count"] == 36
    _verify_preview_bin(Path(anim_c["preview_bin_path"]), 36)


def test_propeller_full_vspaero_embeds_lod_animation_and_report(tmp_path):
    """完整正向 VSPAERO 计算应基于真实 model.lod 渲染 Cl 载荷动画并嵌入 Word 报告。"""
    out_full = tmp_path / "prop_full_lod_anim"
    cfg = AIConfig.from_dict({
        "task": "forward",
        "domain": "propeller",
        "output_dir": str(out_full),
        "mode": "offline",
        "forward_params": {
            "prop_type": "electric",
            "rotor_config": "single",
            "diameter_m": 0.4064,
            "blade_count": 3,
            "pitch_m": 0.2032,
            "rpm": 4000.0,
            "altitude_m": 500.0,
            "vinf_ms": 0.0,
            "revs": 1,
            "steps_per_rev": 16,
            "wake_iters": 1,
            "wake_nodes": 12,
            "n_cpu": 4,
        },
    })
    cfg._finalize()
    res = run_propeller_design(cfg, Logger(log_file=out_full / "run.log", echo=False))
    assert res["ok"] is True
    assert Path(res["report_path"]).is_file()
    assert Path(res["animation_gif_path"]).is_file()
    assert Path(res["animation_mp4_path"]).is_file()
    assert Path(res["animation_cover_path"]).is_file()
    anim = res["metrics"]["propeller"]["animation"]
    assert anim["source"] == "vspaero_lod"
    assert anim["frames_count"] >= 8
    _verify_preview_bin(Path(anim["preview_bin_path"]), anim["frames_count"])
    # Word 报告中应嵌入尾迹封面图（revs=1 时含分布图 + 尾迹封面图共 2 张）及图注
    import zipfile
    with zipfile.ZipFile(res["report_path"], "r") as zf:
        media = [n for n in zf.namelist() if n.startswith("word/media/")]
        assert len(media) >= 2, f"Word 报告内图片数量不足: {media}"
        doc_xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
        assert "螺旋桨三维旋转载荷着色与 BEMT 螺旋尾迹渲染图" in doc_xml
