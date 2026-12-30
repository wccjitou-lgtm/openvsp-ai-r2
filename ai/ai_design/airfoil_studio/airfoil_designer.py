# -*- coding: utf-8 -*-
"""OpenVSP-R2 翼型 AI 设计与优化主控引擎。

支持：
1. 自然语言解析：翼型选型（1,647 个 UIUC 翼型 + NACA 4 位）、XFOIL 真实 2D 粘性极线分析、
   手工几何修型（弯度/厚度/峰位/后缘缝隙/前缘半径/前缘+后缘刚性铰链襟翼）、
   PARSEC-10 遗传算法优化（可由 GUI 的“遗传算法优化”按钮或自然语言触发）；
2. 支持直接加载用户上传的 `.dat` 翼型附件；
3. 自动导出纯 ASCII Selig `.dat` 并生成 OpenVSP `.vsp3` 模型：
   - 若用户附带了 `.vsp3` 整机/螺旋桨案例，自动把新翼型通过 `ReadFileAirfoil` 写入机翼或桨叶剖面；
   - 否则生成单位弦长翼段预览 `.vsp3`，点击“导入OpenVSP”即可在三维主视图直接查看与复用。
"""
from __future__ import annotations

import json
import math
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

try:
    from ..vsp_bridge import VSP_API_LOCK
except Exception:
    VSP_API_LOCK = threading.RLock()

from . import airfoil_core, airfoil_optimizer, airfoil_xfoil
from .airfoil_core import Airfoil
from .airfoil_intent import current_prompt, refine_request
from .airfoil_report import generate_airfoil_figures, generate_airfoil_report


def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def _is_safe_dat_path(raw: str | None) -> Path | None:
    s = str(raw or "").strip()
    if not s or s.replace("/", "\\").startswith("\\\\"):
        return None
    p = Path(s)
    if p.suffix.lower() not in (".dat", ".af"):
        return None
    return p if p.is_file() else None


def _pop_vsp_errors(vsp: Any) -> list[str]:
    out: list[str] = []
    try:
        em = vsp.ErrorMgrSingleton.getInstance()
        guard = 0
        while em.GetNumTotalErrors() > 0 and guard < 100:
            guard += 1
            err = em.PopLastError()
            try:
                code = int(err.GetErrorCode())
                msg = str(err.GetErrorString())
            except Exception:
                code, msg = 0, str(err)
            if code != 0 or msg:
                out.append(f"[{code}] {msg}")
    except Exception:
        pass
    return out


# 常见自然语言翼型别名 → UIUC 文件名
_AIRFOIL_ALIASES: dict[str, str] = {
    "clarky": "clarky",
    "clark-y": "clarky",
    "clark y": "clarky",
    "mh60": "mh60",
    "mh 60": "mh60",
    "mh45": "mh45",
    "mh 45": "mh45",
    "mh61": "mh61",
    "mh 61": "mh61",
    "mh32": "mh32",
    "mh 32": "mh32",
    "hs522": "hs522",
    "hs 522": "hs522",
    "s1223": "s1223",
    "sd7037": "sd7037",
    "sd7062": "sd7062",
    "sd7032": "sd7032",
    "e387": "e387",
    "eppler387": "e387",
    "eppler 387": "e387",
    "e193": "e193",
    "eppler193": "e193",
    "eppler 193": "e193",
    "e195": "e195",
    "e423": "e423",
    "ag24": "ag24",
    "ag35": "ag35",
    "fx63137": "fx63137",
    "fx 63-137": "fx63137",
    "fx63-137": "fx63137",
    "sg6043": "sg6043",
    "s5010": "s5010",
    "s5020": "s5020",
    "dae11": "dae11",
    "dae21": "dae21",
    "goe417a": "goe417a",
    "raf6": "raf6",
    "raf-6": "raf6",
    "raf38": "raf38",
    "naca2412": "naca2412",
    "naca4412": "naca4412",
    "naca0012": "naca0012",
    "naca0015": "naca0015",
    "naca23012": "naca23012",
}


def _find_dat_attachment(config: Any) -> Path | None:
    for item in getattr(config, "attachments", None) or []:
        p = _is_safe_dat_path(item)
        if p:
            return p
    for key in ("case_model", "seed_model", "parent_model"):
        p = _is_safe_dat_path(getattr(config, key, None))
        if p:
            return p
    return None


def _find_vsp3_case(config: Any) -> Path | None:
    candidates = [getattr(config, key, None) for key in ("case_model", "seed_model", "parent_model")]
    candidates.extend(getattr(config, "attachments", None) or [])
    for item in candidates:
        raw = str(item or "").strip()
        if not raw or raw.replace("/", "\\").startswith("\\\\"):
            continue
        p = Path(raw)
        if p.suffix.lower() == ".vsp3" and p.is_file():
            return p
    return None


_SET = r"\s*(?:(?:改|调|调整|设|设置|提高|增大|增加|加大|降低|减小|减少|减薄|加厚)(?:为|到|至)|[=:：为]|目标为?|保持在?)?\s*(?:大?约|近似)?\s*"


def _parse_reynolds(text: str) -> float | None:
    match = re.search(
        rf"(?:Reynolds|Re|雷诺数){_SET}(\d+(?:\.\d+)?)\s*(?:万|(?:e|[×x*]\s*10\^?)\s*(\d+))?",
        text, re.IGNORECASE,
    )
    if match:
        exponent = match[2] or ("4" if match[0].endswith("万") else "0")
        value = float(f"{match[1]}e{exponent}")
        if math.isfinite(value) and value >= 1e3:
            return value
    return None


def _extract_airfoil_name(text: str) -> tuple[str | None, str | None]:
    """返回 (uiuc_or_alias_name, naca4_digits)。"""
    # 先匹配 NACA 4 位（如 NACA 2412 / NACA4415 / NACA 0012）
    m_n4 = re.search(r"(?<![a-z0-9])NACA\s*-?\s*([0-9]{4})(?![a-z0-9])", text, re.IGNORECASE)
    if m_n4:
        code = m_n4.group(1)
        if code.endswith("00"):
            raise ValueError("NACA 四位翼型厚度不能为零，请确认翼型编号")
        return f"NACA {code}", code

    low = text.lower()
    for alias, canon in sorted(_AIRFOIL_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", low):
            return canon, None

    # 尝试匹配 UIUC 库中的直接词条（如 ag24, sd7037, e423, naca23012, fx63137）
    lib = airfoil_core._ensure_library()
    entries = lib.get("entries") or {}
    naca = re.search(r"(?<![a-z0-9])NACA[\s-]*([0-9]+)(?![a-z0-9])", text, re.I)
    if naca:
        key = "naca" + naca[1]
        if entries.get(key, {}).get("valid"):
            return key, None
        raise ValueError("未识别指定的 NACA 翼型，请确认编号或上传 .dat 文件")
    for tok in re.findall(r"(?<![a-zA-Z0-9])[a-zA-Z][a-zA-Z0-9_-]{2,14}(?![a-zA-Z0-9])", text):
        cand = tok.lower().replace("-", "").replace("_", "")
        if cand in entries and entries[cand].get("valid"):
            return cand, None
        if tok.lower() in entries and entries[tok.lower()].get("valid"):
            return tok.lower(), None
    return None, None


def _parse_rules(prompt: str, *, force_ga: bool) -> dict[str, Any]:
    """先保留显式值；继承与模型补充后再填默认值，避免把改回默认值误判为未指定。"""
    text = str(prompt or "").strip()
    af_name, naca_code = _extract_airfoil_name(text)

    # 工况参数
    conditions = {}
    reynolds = _parse_reynolds(text)
    if reynolds is not None:
        conditions["reynolds"] = reynolds
    m_ma = re.search(rf"(?:Mach|Ma|马赫数?){_SET}(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m_ma and 0.0 <= float(m_ma[1]) <= 0.75:
        conditions["mach"] = float(m_ma[1])
    m_nc = re.search(rf"Ncrit{_SET}(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if m_nc:
        conditions["ncrit"] = float(m_nc[1])
    m_step = re.search(rf"(?:迎角)?步长{_SET}(\d+(?:\.\d+)?)", text)
    if m_step:
        conditions["alpha_step"] = float(m_step[1])
    m_ar = re.search(
        r"迎角(?:范围)?[^0-9-，,。；;]{0,8}(-?\d+(?:\.\d+)?)\s*(?:°|度)?\s*(?:~|～|到|至|-)\s*(-?\d+(?:\.\d+)?)\s*(?:°|度)?",
        text,
    )
    text_for_da = text
    if m_ar:
        conditions["alpha_start"] = float(m_ar[1])
        conditions["alpha_end"] = float(m_ar[2])
        text_for_da = text[:m_ar.start()] + (" " * (m_ar.end() - m_ar.start())) + text[m_ar.end():]
    m_da = re.search(
        rf"(?:设计迎角|巡航迎角|迎角){_SET}(-?\d+(?:\.\d+)?)",
        text_for_da,
    )
    if m_da:
        conditions["design_alpha"] = float(m_da[1])

    # 修型参数（与 airfoil_core.modify_airfoil 参数名严格一致）
    mod_params: dict[str, Any] = {}
    m_cd = re.search(r"弯度(?:增加|提高|增大|加大)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_cd:
        mod_params["camber_delta"] = float(m_cd.group(1)) / 100.0
    m_cd_neg = re.search(r"弯度(?:减小|降低|减少)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_cd_neg:
        mod_params["camber_delta"] = -float(m_cd_neg.group(1)) / 100.0
    m_td = re.search(r"厚度(?:增加|加厚|增大)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_td:
        mod_params["thickness_delta"] = float(m_td.group(1)) / 100.0
    m_td_neg = re.search(r"厚度(?:减小|减薄|降低)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_td_neg:
        mod_params["thickness_delta"] = -float(m_td_neg.group(1)) / 100.0

    # 绝对目标厚度与弯度（修型或优化通用）
    target_thickness = None
    m_tt = re.search(rf"厚度{_SET}(\d+(?:\.\d+)?)\s*[%％](?!\s*[~～到至-])", text)
    if m_tt:
        v = float(m_tt.group(1))
        if not 4.0 <= v <= 30.0:
            raise ValueError("请确认目标厚度，支持范围为 4% 至 30%")
        target_thickness = v / 100.0
    target_camber = None
    m_tc = re.search(rf"弯度{_SET}(-?\d+(?:\.\d+)?)\s*[%％](?!\s*[~～到至-])", text)
    if m_tc:
        v = float(m_tc.group(1))
        if not -5.0 <= v <= 12.0:
            raise ValueError("请确认目标弯度，支持范围为 -5% 至 12%")
        target_camber = v / 100.0
    m_cp = re.search(r"最大弯度位置(?:后移|增加)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_cp:
        mod_params["camber_x_delta"] = float(m_cp.group(1)) / 100.0
    m_cp_neg = re.search(r"最大弯度位置(?:前移|减小)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_cp_neg:
        mod_params["camber_x_delta"] = -float(m_cp_neg.group(1)) / 100.0
    m_tp = re.search(r"最大厚度位置(?:后移|增加)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_tp:
        mod_params["thickness_x_delta"] = float(m_tp.group(1)) / 100.0
    m_tp_neg = re.search(r"最大厚度位置(?:前移|减小)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_tp_neg:
        mod_params["thickness_x_delta"] = -float(m_tp_neg.group(1)) / 100.0
    m_te_gap = re.search(r"后缘缝隙[^0-9]{0,6}(\d+(?:\.\d+)?)\s*%", text)
    if m_te_gap:
        mod_params["te_gap_enabled"] = True
        mod_params["te_gap"] = float(m_te_gap.group(1)) / 100.0
    m_le_r = re.search(r"前缘半径(?:缩放|比例|乘)?[^0-9]{0,6}(\d+(?:\.\d+)?)", text)
    if m_le_r:
        v = float(m_le_r.group(1))
        if 0.5 <= v <= 2.0:
            mod_params["le_radius_enabled"] = True
            mod_params["le_ratio"] = v

    # 后缘/前缘襟翼
    edge = "te"
    for match in re.finditer(
        r"(前缘|后缘)?(?:襟翼(?:下偏|偏转|偏角)[^0-9-]{0,6}(-?\d+(?:\.\d+)?)"
        r"|(?:襟翼)?铰链(?:位置)?[^0-9]{0,6}(\d+(?:\.\d+)?)\s*[%％])", text,
    ):
        if match[1] or match[2]:
            edge = "le" if match[1] == "前缘" else "te"
        if match[2]:
            mod_params[f"{edge}_flap_enabled"] = True
            mod_params[f"{edge}_flap_angle"] = float(match[2])
        else:
            mod_params[f"{edge}_hinge_x"] = float(match[3]) / 100.0
    for edge in ("le", "te"):
        if not mod_params.get(f"{edge}_flap_enabled"):
            mod_params.pop(f"{edge}_hinge_x", None)

    # 翼型库筛选条件
    filter_params: dict[str, Any] = {}
    m_tr = re.search(r"厚度[^0-9]{0,6}(\d+(?:\.\d+)?)\s*%?\s*(?:~|～|到|至|-)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_tr:
        filter_params["thickness_min"] = float(m_tr.group(1)) / 100.0
        filter_params["thickness_max"] = float(m_tr.group(2)) / 100.0
    m_cr = re.search(r"弯度[^0-9]{0,6}(\d+(?:\.\d+)?)\s*%?\s*(?:~|～|到|至|-)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m_cr:
        filter_params["camber_min"] = float(m_cr.group(1)) / 100.0
        filter_params["camber_max"] = float(m_cr.group(2)) / 100.0

    # 优化目标权重
    opt_weights = {}
    if re.search(r"反射|自配平|低力矩|飞翼|零力矩|低\s*Cm", text, re.IGNORECASE):
        opt_weights = {"w_ld": 5.0, "w_clmax": 2.0, "w_cm": 8.0}
    elif re.search(r"高升力|低失速|大\s*CLmax|起降|短距", text, re.IGNORECASE):
        opt_weights = {"w_ld": 3.5, "w_clmax": 8.0, "w_cm": 1.0}
    elif re.search(r"高升阻比|低阻|长航时|巡航效率", text, re.IGNORECASE):
        opt_weights = {"w_ld": 8.0, "w_clmax": 2.0, "w_cm": 1.0}

    # 模式判定
    is_design_goal = bool(
        not af_name
        and not naca_code
        and opt_weights
        and re.search(r"设计|研制|生成|构造|定制", text)
        and not re.search(r"筛选|推荐|查找|选型|挑一个|选一款", text)
    )
    is_opt = bool(
        force_ga
        or is_design_goal
        or re.search(r"优化|遗传算法|(?<![a-z0-9])GA(?![a-z0-9])|PARSEC|寻优|反设计|提升升阻比", text, re.IGNORECASE)
    )
    is_search = bool(re.search(r"筛选|推荐|查找|选型|挑一个|选一款", text) and not af_name)
    is_mod = bool(mod_params or ((target_thickness is not None or target_camber is not None) and not is_search))
    if is_opt:
        mode = "optimize"
    elif is_mod:
        mode = "modify"
    elif is_search:
        mode = "library_search"
    else:
        mode = "analyze" if re.search(r"分析|计算|评估|校核", text) else None

    return {
        "mode": mode,
        "airfoil_name": af_name,
        "naca_code": naca_code,
        "conditions": conditions,
        "modify_params": mod_params,
        "target_thickness": target_thickness,
        "target_camber": target_camber,
        "filter_params": filter_params,
        "opt_weights": opt_weights,
        "is_reflex_goal": bool(re.search(r"反射|自配平|飞翼", text)),
        "apply_to_model": bool(re.search(r"替换|应用到|写入|导入|更新.*翼型|机翼|桨叶", text)),
    }


def _fill_defaults(req: dict[str, Any], inherited: dict[str, float] | None = None) -> dict[str, Any]:
    req["conditions"] = {**airfoil_xfoil.normalize_conditions(), **(inherited or {}), **req["conditions"]}
    req["opt_weights"] = {"w_ld": 6.0, "w_clmax": 3.0, "w_cm": 1.0, **req["opt_weights"]}
    if not req["mode"]:
        modify = req["modify_params"] or any(req[k] is not None for k in ("target_thickness", "target_camber"))
        req["mode"] = "modify" if modify else "analyze"
    return req


def parse_airfoil_request(prompt: str, *, force_ga: bool = False) -> dict[str, Any]:
    """将自然语言解析为翼型设计请求字典（模式/基准翼型/工况/修型参数/优化权重）。"""
    return _fill_defaults(_parse_rules(prompt, force_ga=force_ga))


def _load_initial_airfoil(req: dict[str, Any], dat_path: Path | None) -> tuple[Airfoil, str]:
    if dat_path is not None and dat_path.is_file():
        text = dat_path.read_text(encoding="utf-8", errors="replace")
        af = airfoil_core.parse_dat_text(text, name=dat_path.stem)
        return af, f"上传文件 ({dat_path.name})"
    if req.get("naca_code"):
        code = str(req["naca_code"])
        af = airfoil_core.naca4(code, n_pts=141)
        return af, f"NACA 4 位解析生成 ({af.name})"
    if req.get("airfoil_name"):
        af = airfoil_core.load_library_airfoil(str(req["airfoil_name"]))
        return af, f"UIUC 翼型库 ({af.name})"
    # 无显式名称时的默认基准：飞翼/反射优先 MH60，其余 NACA 2412
    if req.get("is_reflex_goal"):
        try:
            af = airfoil_core.load_library_airfoil("mh60")
            return af, "默认反射基准 (UIUC mh60)"
        except Exception:
            pass
    af = airfoil_core.naca4("2412", n_pts=141)
    return af, "默认通用基准 (NACA 2412)"


def _save_for_export(af: Any, path: Path) -> None:
    """导出翼型：含折线/襟翼（或任意表面 x 非单调）时保留原始几何，否则平滑加密到 141 点/面。"""
    i_le = int(af.x.argmin()) if hasattr(af, "x") and len(af.x) else 0
    up_x = af.x[:i_le + 1][::-1] if hasattr(af, "x") else []
    lo_x = af.x[i_le:] if hasattr(af, "x") else []
    is_mono = (
        len(up_x) >= 2 and len(lo_x) >= 2
        and all(float(up_x[i + 1]) >= float(up_x[i]) - 1e-12 for i in range(len(up_x) - 1))
        and all(float(lo_x[i + 1]) >= float(lo_x[i]) - 1e-12 for i in range(len(lo_x) - 1))
        and not bool(getattr(af, "has_flap", False))
    )
    if is_mono:
        af.resample(141).save(path)
    else:
        af.save(path)


def build_airfoil_vsp3(
    af: Airfoil,
    dat_file: Path,
    output_dir: Path,
    *,
    case_vsp3: Path | None = None,
    logger: Any = None,
) -> tuple[str | None, str]:
    """把设计翼型写入 OpenVSP `.vsp3`（替换已有案例翼型，或生成标准翼段预览）。"""
    try:
        from ..vsp_bridge import ensure_openvsp
        vsp = ensure_openvsp()
    except Exception as exc:
        return None, f"OpenVSP Python API 不可用，跳过 .vsp3 生成（已导出 {dat_file.name}）: {exc}"

    # OpenVSP ReadFileAirfoil 需要纯 ASCII 路径，每次使用独立隔离目录避免并发冲突与中文用户名失败
    import uuid
    from .airfoil_xfoil import _ascii_work_dir
    ascii_tmp = _ascii_work_dir() / f"af_vsp_{uuid.uuid4().hex[:10]}"
    vsp_cleared = False
    try:
        ascii_tmp.mkdir(parents=True, exist_ok=True)
        safe_stem = re.sub(r"[^A-Za-z0-9_]+", "_", af.name or "airfoil").strip("_") or "airfoil"
        ascii_dat = ascii_tmp / f"{safe_stem}.dat"
        _save_for_export(af, ascii_dat)

        with VSP_API_LOCK:
            vsp_cleared = True
            vsp.ClearVSPModel()
            _pop_vsp_errors(vsp)
            if case_vsp3 is not None and case_vsp3.is_file():
                # 若案例路径含非 ASCII，先拷入 ASCII 临时目录再读取
                ascii_in = ascii_tmp / "case_in.vsp3"
                shutil.copy2(case_vsp3, ascii_in)
                vsp.ReadVSPFile(str(ascii_in))
                vsp.Update()
                geoms = list(vsp.FindGeoms())
                updated_geoms: list[str] = []
                read_errs: list[str] = []
                for gid in geoms:
                    gtype = vsp.GetGeomTypeName(gid)
                    gname = vsp.GetGeomName(gid)
                    if gtype == "Wing" and any(k in gname.lower() for k in ("wing", "main", "canard", "rear", "airfoil_", "主翼", "机翼", "前翼", "后翼")):
                        xss = vsp.GetXSecSurf(gid, 0)
                        n_xsec = vsp.GetNumXSec(xss)
                        for idx in range(n_xsec):
                            vsp.ChangeXSecShape(xss, idx, vsp.XS_FILE_AIRFOIL)
                            xsec = vsp.GetXSec(xss, idx)
                            _pop_vsp_errors(vsp)
                            vsp.ReadFileAirfoil(xsec, str(ascii_dat))
                            errs = _pop_vsp_errors(vsp)
                            if errs:
                                read_errs.extend(errs[:2])
                        updated_geoms.append(f"{gname}(Wing)")
                    elif gtype in ("Prop", "Propeller"):
                        xss = vsp.GetXSecSurf(gid, 0)
                        n_xsec = vsp.GetNumXSec(xss)
                        # 桨根 station 0 保留椭圆，外段 1..n-1 写入新翼型
                        for idx in range(1, n_xsec):
                            vsp.ChangeXSecShape(xss, idx, vsp.XS_FILE_AIRFOIL)
                            xsec = vsp.GetXSec(xss, idx)
                            _pop_vsp_errors(vsp)
                            vsp.ReadFileAirfoil(xsec, str(ascii_dat))
                            errs = _pop_vsp_errors(vsp)
                            if errs:
                                read_errs.extend(errs[:2])
                        updated_geoms.append(f"{gname}(Propeller)")
                if read_errs:
                    raise RuntimeError(f"ReadFileAirfoil 报错: {'; '.join(read_errs[:3])}")
                vsp.Update()
                ascii_out = ascii_tmp / f"{safe_stem}_applied.vsp3"
                vsp.WriteVSPFile(str(ascii_out), vsp.SET_ALL)
                dst_vsp3 = output_dir / f"{case_vsp3.stem}_{safe_stem}.vsp3"
                shutil.copy2(ascii_out, dst_vsp3)
                note = (
                    f"已将新翼型 {af.name} 写入参考模型 {case_vsp3.name} 的部件："
                    + ("、".join(updated_geoms) if updated_geoms else "（未找到匹配主翼/螺旋桨，保留原几何）")
                    + "；点击“导入OpenVSP”即可查看更新后的三维模型。"
                )
                return str(dst_vsp3), note

            # 无参考 .vsp3：生成标准 1 m 弦长 × 2 m 展长翼段预览模型
            wid = vsp.AddGeom("WING", "")
            vsp.SetGeomName(wid, f"Airfoil_{safe_stem}")
            xss = vsp.GetXSecSurf(wid, 0)
            read_errs = []
            for idx in (0, 1):
                vsp.ChangeXSecShape(xss, idx, vsp.XS_FILE_AIRFOIL)
                xsec = vsp.GetXSec(xss, idx)
                _pop_vsp_errors(vsp)
                vsp.ReadFileAirfoil(xsec, str(ascii_dat))
                errs = _pop_vsp_errors(vsp)
                if errs:
                    read_errs.extend(errs[:2])
            if read_errs:
                raise RuntimeError(f"ReadFileAirfoil 报错: {'; '.join(read_errs[:3])}")
            xsec1 = vsp.GetXSec(xss, 1)
            for pname, pval in (("Span", 1.0), ("Root_Chord", 1.0), ("Tip_Chord", 1.0), ("Sweep", 0.0)):
                pid = vsp.GetXSecParm(xsec1, pname)
                if pid:
                    vsp.SetParmVal(pid, float(pval))
            vsp.Update()
            ascii_out = ascii_tmp / f"{safe_stem}_preview.vsp3"
            vsp.WriteVSPFile(str(ascii_out), vsp.SET_ALL)
            dst_vsp3 = output_dir / f"airfoil_{safe_stem}.vsp3"
            shutil.copy2(ascii_out, dst_vsp3)
            note = f"已生成 1.0 m 弦长翼段预览模型 {dst_vsp3.name}（已通过 ReadFileAirfoil 嵌入 {dat_file.name}），点击“导入OpenVSP”即可在三维主视图检查翼型截面。"
            return str(dst_vsp3), note
    except Exception as exc:
        if logger is not None:
            logger.warn(f"生成翼型 OpenVSP .vsp3 失败: {exc}")
        return None, f"生成 .vsp3 失败（已成功导出 {dat_file.name}）: {exc}"
    finally:
        if vsp_cleared:
            try:
                with VSP_API_LOCK:
                    vsp.ClearVSPModel()
            except Exception:
                pass
        shutil.rmtree(ascii_tmp, ignore_errors=True)


def _build_request_from_forward_params(fp: dict[str, Any], *, force_ga: bool = False) -> dict[str, Any]:
    """将嵌入式翼型正向设计面板的结构化参数归一化为翼型设计请求字典。"""
    source = str(fp.get("source") or "library").strip().lower()
    af_name = str(fp.get("airfoil_name") or "").strip() or None
    naca_code = str(fp.get("naca_code") or "").strip() or None
    if source == "naca4":
        digits = re.sub(r"\D", "", naca_code or "")
        if len(digits) in (3, 4):
            naca_code = digits.zfill(4)
            af_name = f"NACA {naca_code}"
        else:
            naca_code = "2412"
            af_name = "NACA 2412"
    elif source == "library":
        naca_code = None
        if not af_name:
            af_name = "clarky"
    elif source == "upload":
        naca_code = None

    def _f(val: Any, default: float) -> float:
        try:
            v = float(val)
            return v if math.isfinite(v) else default
        except (TypeError, ValueError):
            return default

    cond_in = dict(fp.get("conditions") or {})
    conditions = {
        "reynolds": max(1e4, min(5e7, _f(cond_in.get("reynolds", fp.get("reynolds")), 5.0e5))),
        "mach": max(0.0, min(0.75, _f(cond_in.get("mach", fp.get("mach")), 0.06))),
        "ncrit": max(1.0, min(14.0, _f(cond_in.get("ncrit", fp.get("ncrit")), 9.0))),
        "alpha_start": _f(cond_in.get("alpha_start", fp.get("alpha_start")), -4.0),
        "alpha_end": _f(cond_in.get("alpha_end", fp.get("alpha_end")), 14.0),
        "alpha_step": max(0.25, _f(cond_in.get("alpha_step", fp.get("alpha_step")), 1.0)),
        "design_alpha": _f(cond_in.get("design_alpha", fp.get("design_alpha")), 4.0),
    }

    mod_in = dict(fp.get("modify_params") or {})
    mod_params: dict[str, Any] = {}
    has_mod = False
    for key in ("camber_delta", "camber_x_delta", "thickness_delta", "thickness_x_delta"):
        v = _f(mod_in.get(key, fp.get(key)), 0.0)
        if abs(v) > 1e-6:
            mod_params[key] = v
            has_mod = True
    if bool(mod_in.get("te_gap_enabled", fp.get("te_gap_enabled", False))):
        mod_params["te_gap_enabled"] = True
        mod_params["te_gap"] = _f(mod_in.get("te_gap", fp.get("te_gap")), 0.005)
        has_mod = True
    if bool(mod_in.get("le_radius_enabled", fp.get("le_radius_enabled", False))):
        mod_params["le_radius_enabled"] = True
        mod_params["le_ratio"] = _f(mod_in.get("le_ratio", fp.get("le_ratio")), 1.2)
        mod_params["le_blend"] = _f(mod_in.get("le_blend", fp.get("le_blend")), 0.08)
        has_mod = True
    if bool(mod_in.get("le_flap_enabled", fp.get("le_flap_enabled", False))):
        ang = _f(mod_in.get("le_flap_angle", fp.get("le_flap_angle")), 0.0)
        if abs(ang) > 1e-6:
            mod_params["le_flap_enabled"] = True
            mod_params["le_flap_angle"] = ang
            mod_params["le_hinge_x"] = _f(mod_in.get("le_hinge_x", fp.get("le_hinge_x")), 0.15)
            has_mod = True
    if bool(mod_in.get("te_flap_enabled", fp.get("te_flap_enabled", False))):
        ang = _f(mod_in.get("te_flap_angle", fp.get("te_flap_angle")), 0.0)
        if abs(ang) > 1e-6:
            mod_params["te_flap_enabled"] = True
            mod_params["te_flap_angle"] = ang
            mod_params["te_hinge_x"] = _f(mod_in.get("te_hinge_x", fp.get("te_hinge_x")), 0.75)
            has_mod = True

    opt_in = dict(fp.get("opt_params") or {})
    opt_weights = {
        "w_ld": max(0.0, _f(opt_in.get("w_ld", fp.get("w_ld")), 6.0)),
        "w_clmax": max(0.0, _f(opt_in.get("w_clmax", fp.get("w_clmax")), 3.0)),
        "w_cm": max(0.0, _f(opt_in.get("w_cm", fp.get("w_cm")), 1.0)),
    }
    req_mode = str(fp.get("airfoil_mode") or "").strip().lower()
    # 面板总会发送优化页参数，即使用户只选择手工修型。
    target_thickness = fp.get("target_thickness")
    if force_ga or req_mode == "optimize":
        target_thickness = opt_in.get("target_thickness", target_thickness)
    if target_thickness is not None:
        tt = _f(target_thickness, 0.12)
        target_thickness = (tt / 100.0) if tt > 1.0 else tt

    target_camber = fp.get("target_camber")
    if target_camber is not None:
        tc = _f(target_camber, 0.0)
        target_camber = tc / 100.0 if abs(tc) > 1.0 else tc
    if force_ga or req_mode == "optimize":
        mode = "optimize"
    elif req_mode == "analyze":
        mode = "analyze"
    elif req_mode == "modify" or (not req_mode and (has_mod or target_thickness is not None or target_camber is not None)):
        mode = "modify"
    else:
        mode = "analyze"

    return {
        "mode": mode,
        "airfoil_name": af_name,
        "naca_code": naca_code,
        "dat_path": str(fp.get("dat_path") or "").strip() or None,
        "conditions": conditions,
        "modify_params": mod_params,
        "target_thickness": target_thickness,
        "target_camber": target_camber,
        "filter_params": {},
        "opt_weights": opt_weights,
        "opt_population": int(_f(opt_in.get("population_size", fp.get("population_size")), 6)),
        "opt_generations": int(_f(opt_in.get("generations", fp.get("generations")), 3)),
        "opt_seed": int(_f(opt_in.get("seed", fp.get("seed")), 42)),
        "is_reflex_goal": False,
        "apply_to_model": True,
        "quick_model_only": bool(fp.get("quick_model_only", False)),
    }


def _export_stem(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "airfoil").strip("_") or "airfoil"
    if re.match(r"^(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)", stem, re.I):
        raise ValueError("翼型名称不能用作本地文件名")
    return stem


def _legacy_parent_dat(config: Any, parent: dict[str, Any], name: str) -> Airfoil:
    # 只有调用方指定的 result.json 可以授予目录访问权。先检查文件名和目录，
    # 不对结果中任意路径做 stat/resolve（尤其是 UNC、设备名和目录联接）。
    result_path = str(getattr(config, "parent_result", "") or "")
    raw = parent.get("airfoil_dat_path") or (parent.get("exports") or {}).get("airfoil_dat")
    if not result_path or not isinstance(raw, str) or not raw:
        raise ValueError
    if any(s.replace("/", "\\").startswith("\\\\") for s in (result_path, raw)):
        raise ValueError
    anchor = Path(result_path)
    if anchor.suffix.lower() != ".json" or not anchor.is_file():
        raise ValueError
    path = Path(raw)
    if path.name.lower() != _export_stem(name).lower() + ".dat":
        raise ValueError
    if path.parent not in (Path("."), anchor.parent) or ".." in path.parts:
        raise ValueError
    root = anchor.resolve(strict=True).parent
    local = root / path.name
    if local.is_symlink() or local.resolve(strict=True).parent != root or not local.is_file():
        raise ValueError
    if local.stat().st_size > 4 * 1024 * 1024:
        raise ValueError
    return Airfoil.from_file(local, name=name)


def _restore_parent(config: Any, parent: dict[str, Any]) -> tuple[Airfoil, dict[str, float]]:
    try:
        info = parent["metrics"]["airfoil"]
        name = info["name"]
        conditions = info["conditions"]
        if not isinstance(name, str) or not re.fullmatch(r"[\w .()+-]{1,160}", name):
            raise ValueError
        _export_stem(name)
        if not isinstance(conditions, dict) or not conditions.keys() & airfoil_xfoil.normalize_conditions().keys():
            raise ValueError
        inherited = airfoil_xfoil.normalize_conditions(conditions)
        for key, value in conditions.items():
            if key in inherited and (type(value) not in (int, float) or value != inherited[key]):
                raise ValueError
        if "coords" not in info:
            return _legacy_parent_dat(config, parent, name), inherited
        coords = info["coords"]
        if not isinstance(coords, list) or not 10 <= len(coords) <= 100000:
            raise ValueError
        for point in coords:
            if not isinstance(point, list) or len(point) != 2 or not all(
                type(v) in (int, float) and -2 <= v <= 2 for v in point
            ):
                raise ValueError
        return airfoil_core.from_coords(coords, name=name), inherited
    except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError, RuntimeError):
        raise ValueError("无法安全恢复上一轮最终翼型和工况，请提供有效的翼型设计结果与同目录 .dat 文件") from None


def _changes(previous: Airfoil | None, inherited: dict[str, float],
             final: Airfoil, conditions: dict[str, float]) -> dict[str, Any]:
    if previous is None:
        return {}
    before = {"airfoil_name": previous.name, **inherited, **previous.properties()}
    after = {"airfoil_name": final.name, **conditions, **final.properties()}
    return {key: {"before": before[key], "after": value}
            for key, value in after.items() if key in before and before[key] != value}


def _modify(baseline: Airfoil, req: dict[str, Any], logger: Any) -> Airfoil:
    mp = dict(req["modify_params"])
    for key in ("thickness", "camber"):
        target = req.get(f"target_{key}")
        if target is not None:
            mp.setdefault(f"{key}_delta", target - getattr(baseline.props, f"max_{key}"))
    if not mp:
        return baseline
    logger.status(f"执行翼型几何修型：{mp}")
    out = airfoil_core.modify_airfoil(baseline, mp)
    final = out if isinstance(out, Airfoil) else airfoil_core.from_coords(out["coords"])
    final.name = f"{baseline.name}_mod"
    return final


def _target_checks(req: dict[str, Any], props: dict[str, float], baseline: Airfoil | None,
                   ga_result: dict[str, Any] | None) -> tuple[dict[str, Any], str]:
    details = {}
    notes = []
    for key, label in (("thickness", "厚度"), ("camber", "弯度")):
        filters = req.get("filter_params") or {}
        if req["mode"] == "library_search" and f"{key}_min" in filters and f"{key}_max" in filters:
            low, high = filters[f"{key}_min"], filters[f"{key}_max"]
            actual = props[f"max_{key}"]
            met = low <= actual <= high
            details[key] = {"min": low, "max": high, "actual": actual, "met": met}
            notes.append(f"{label}范围 {low:.2%} 至 {high:.2%}，实际 {actual:.2%}，"
                         f"{'达标' if met else '未达标'}。")
            continue
        target = req.get(f"target_{key}")
        delta = req["modify_params"].get(f"{key}_delta")
        if target is None and delta is not None and baseline and req["mode"] == "modify":
            target = getattr(baseline.props, f"max_{key}") + delta
        if target is None:
            continue
        # 修型容差为弦长的 0.1%；优化厚度沿用 PARSEC 求解器的约束。
        tolerance = 0.001
        if ga_result is not None and key == "thickness":
            tolerance = (ga_result.get("options") or {}).get("thickness_tol", 0.02)
        actual = props[f"max_{key}"]
        deviation = round(actual - target, 8)
        met = abs(deviation) <= tolerance
        details[key] = {"target": target, "actual": actual, "deviation": deviation,
                        "tolerance": tolerance, "met": met}
        notes.append(f"{label}目标{target:.2%}，实际{actual:.2%}，偏差{deviation*100:+.3f}个百分点"
                     f"（容差±{tolerance*100:.2f}个百分点，{'达标' if met else '未达标'}）。")
    return details, "".join(notes)


def _exported(path: str | Path | None, suffix: str) -> bool:
    if not path:
        return False
    p = Path(path)
    try:
        return p.suffix.lower() == suffix and p.is_file() and p.stat().st_size > 0
    except OSError:
        return False


def run_airfoil_design(config: Any, logger: Any, *, provider_chat: Any = None,
                       parent: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行完整翼型 AI 设计/分析/修型/优化流程，产出 .dat / .vsp3 / .docx / result.json。"""
    t0 = time.time()
    out_dir = Path(config.output_dir)
    prompt = str(getattr(config, "prompt", "") or "")
    task_name = str(getattr(config, "task", "design") or "design").lower()
    force_ga = task_name == "ga"
    forward_params = dict(getattr(config, "forward_params", None) or {})
    if task_name == "modify" and parent is None:
        raise ValueError("连续修改缺少上一轮翼型设计结果")
    previous, inherited = _restore_parent(config, parent) if parent is not None else (None, {})
    if previous is not None:
        prompt = current_prompt(prompt)
    # 上轮附件可能是修型前的原始数据，连续修改默认以成品为准。
    dat_att = None
    if previous is None or re.search(r"上传|附件|\.dat(?![a-z0-9])", prompt, re.I):
        dat_att = _find_dat_attachment(config)
    llm_fields = []
    if forward_params or task_name == "forward":
        req = _build_request_from_forward_params(forward_params, force_ga=force_ga)
        logger.status(
            f"已载入翼型正向设计参数：模式={req['mode']}，翼型={req.get('airfoil_name') or req.get('naca_code') or '上传.dat'}，"
            f"Re={req['conditions']['reynolds']:.3g}，Ma={req['conditions']['mach']:.2f}"
        )
    else:
        req = _parse_rules(prompt, force_ga=force_ga)
        if provider_chat is not None:
            llm_fields = refine_request(config, provider_chat, req, inherited, previous, dat_att is not None)
        if previous and not any((dat_att, req["conditions"], req["modify_params"],
                                 req["target_thickness"] is not None, req["target_camber"] is not None,
                                 req["airfoil_name"], req["mode"] == "optimize")):
            raise ValueError("未识别本轮翼型修改，请确认参数名称和目标值")
        _fill_defaults(req, inherited)
    out_dir.mkdir(parents=True, exist_ok=True)
    cond = req["conditions"]
    mode = req["mode"]

    logger.plan(
        f"翼型设计（模式={mode}）: Re={cond['reynolds']:.3g}, Ma={cond['mach']:.2f}, "
        f"α={cond['alpha_start']:.1f}°~{cond['alpha_end']:.1f}° (设计迎角 {cond['design_alpha']:.1f}°)"
    )

    warnings: list[str] = []
    degradation: list[str] = []
    if dat_att is None and req.get("dat_path"):
        cand_dat = _is_safe_dat_path(req["dat_path"])
        if cand_dat is not None:
            dat_att = cand_dat
        else:
            warnings.append(f"忽略无效或非法的翼型路径（仅允许本地 .dat/.af 文件，禁止 UNC 路径）: {req['dat_path']}")
    case_vsp3 = _find_vsp3_case(config)
    candidates_summary: list[dict[str, Any]] = []
    ga_result: dict[str, Any] | None = None
    baseline_af: Airfoil | None = None
    baseline_polar_res: dict[str, Any] | None = None

    def initial_airfoil() -> tuple[Airfoil, str]:
        if previous is not None and not dat_att and not req["airfoil_name"]:
            return previous, "上一轮最终翼型"
        return _load_initial_airfoil(req, dat_att)

    # 快速建模模式：直接生成/修型翼型 → 导出 .dat 与 OpenVSP .vsp3（不跑 XFOIL）
    quick = bool(req.get("quick_model_only"))
    fallback = False
    if quick:
        baseline_af, source_desc = initial_airfoil()
        final_af = _modify(baseline_af, req, logger)
        final_polar_res = {}
    elif mode == "library_search":
        fp = req["filter_params"]
        t_min = fp.get("thickness_min", 0.09)
        t_max = fp.get("thickness_max", 0.16)
        c_min = fp.get("camber_min", 0.0 if req["is_reflex_goal"] else 0.015)
        c_max = fp.get("camber_max", 0.03 if req["is_reflex_goal"] else 0.065)
        logger.status(f"正在检索 1,647 个 UIUC 翼型库（厚度 {t_min*100:.0f}%~{t_max*100:.0f}%，弯度 {c_min*100:.1f}%~{c_max*100:.1f}%）...")
        lib_res = airfoil_core.list_library(
            thickness_min=t_min, thickness_max=t_max,
            camber_min=c_min, camber_max=c_max,
            sort="thickness", limit=24,
        )
        items = lib_res.get("items") or []
        if not items:
            items = airfoil_core.list_library(thickness_min=0.07, thickness_max=0.20, limit=12).get("items") or []
            degradation.append("严格筛选条件无匹配，已放宽至仅限制厚度 7%~20%")
            fallback = True
        # 挑最多 6 个代表性候选跑真实 XFOIL 对比排名
        stride = max(1, len(items) // 6)
        shortlist = items[::stride][:6]
        best_score = -1e9
        best_af = None
        best_res = None
        w = req["opt_weights"]
        for it in shortlist:
            try:
                cand_af = airfoil_core.load_library_airfoil(it["name"])
                xr = airfoil_xfoil.analyze_airfoil(cand_af, cond, timeout_s=15.0)
                if xr.get("ok"):
                    m = xr["metrics"]
                    d_req = float(cond.get("design_alpha", 4.0))
                    d_eff = m.get("design_alpha_effective")
                    d_ok = (m.get("design_point_available", True) is not False
                            and m.get("ld_design") is not None
                            and (d_eff is None or abs(float(d_eff) - d_req) <= 1e-3))
                    if not d_ok:
                        warnings.append(f"候选翼型 {it['name']} 缺少匹配设计迎角 {d_req:.2f}° 的有效数据，已跳过排名")
                        continue
                    cm_val = float(m["cm_design"]) if m.get("cm_design") is not None else 0.0
                    sc = w["w_ld"] * float(m["ld_design"]) + w["w_clmax"] * float(m.get("cl_max", 0)) - w["w_cm"] * abs(cm_val)
                    candidates_summary.append({
                        "name": it["name"], "family": it.get("family"),
                        "thickness": it.get("thickness"), "camber": it.get("camber"),
                        "ld_max": m.get("ld_max"), "ld_design": m.get("ld_design"),
                        "cl_max": m.get("cl_max"), "cm_design": m.get("cm_design"),
                        "design_alpha_effective": d_eff,
                        "score": round(sc, 3),
                    })
                    if sc > best_score:
                        best_score, best_af, best_res = sc, cand_af, xr
            except Exception:
                continue
        candidates_summary.sort(key=lambda x: -float(x.get("score") or -1e9))
        if best_af is None:
            best_af, source_desc = initial_airfoil()
            best_res = airfoil_xfoil.analyze_airfoil(best_af, cond)
            degradation.append(f"翼型库无有效 XFOIL 候选，已回退基准翼型 {best_af.name}")
            fallback = True
        else:
            source_desc = f"UIUC 翼型库 XFOIL 优选（实算 {len(candidates_summary)} 款候选）"
        final_af = best_af
        final_polar_res = best_res or {}
    else:
        baseline_af, source_desc = initial_airfoil()
        logger.status(f"基准翼型已加载：{baseline_af.name}（{source_desc}）")
        baseline_polar_res = airfoil_xfoil.analyze_airfoil(baseline_af, cond, timeout_s=25.0)
        if baseline_polar_res.get("warnings"):
            warnings.extend(baseline_polar_res["warnings"])

        if mode == "modify":
            final_af = _modify(baseline_af, req, logger)
            final_polar_res = (baseline_polar_res if final_af is baseline_af else
                               airfoil_xfoil.analyze_airfoil(final_af, cond, timeout_s=25.0))
        elif mode == "optimize":
            ga_cfg = dict(getattr(config, "ga", None) or {})
            opts = {
                "population_size": min(12, max(4, int(req.get("opt_population") or ga_cfg.get("population", 6) or 6))),
                "generations": min(8, max(2, int(req.get("opt_generations") or ga_cfg.get("generations", 3) or 3))),
                "seed": int(req.get("opt_seed") or ga_cfg.get("seed", 42) or 42),
                "timeout_s": min(180.0, float(ga_cfg.get("time_budget_s", 75.0) or 75.0)),
                **req["opt_weights"],
            }
            if req.get("target_thickness") is not None:
                opts["target_thickness"] = req["target_thickness"]
            logger.status(f"启动 PARSEC-10 遗传算法优化（种群 {opts['population_size']} × {opts['generations']} 代，真实 XFOIL 评估）...")
            try:
                ga_result = airfoil_optimizer.optimize_airfoil(baseline_af, cond, opts)
            except Exception:
                ga_result = {"ok": False, "warnings": ["PARSEC-10 优化器异常退出"]}
            if ga_result.get("warnings"):
                warnings.extend(ga_result["warnings"])
            if (
                ga_result.get("ok")
                and (ga_result.get("best") or {}).get("source") != "baseline_fallback"
                and (ga_result.get("best") or {}).get("coords")
            ):
                final_af = airfoil_core.from_coords(ga_result["best"]["coords"], name=f"{baseline_af.name}_opt")
                final_polar_res = airfoil_xfoil.analyze_airfoil(final_af, cond, timeout_s=25.0)
            else:
                final_af = baseline_af
                final_polar_res = baseline_polar_res
                degradation.append(f"PARSEC-10 GA 优化未生效，已回退基准翼型 {baseline_af.name}")
                fallback = True
        else:
            final_af = baseline_af
            final_polar_res = baseline_polar_res

    # 导出 Selig .dat 与极线 CSV
    safe_name = _export_stem(final_af.name)
    dat_path = out_dir / f"{safe_name}.dat"
    _save_for_export(final_af, dat_path)

    polar = (final_polar_res or {}).get("polar") or {}
    csv_path = None
    if polar.get("alpha"):
        csv_path = out_dir / f"{safe_name}_polar.csv"
        lines = ["alpha_deg,CL,CD,Cm,LD"]
        for a, cl, cd, cm, ld in zip(polar["alpha"], polar["cl"], polar["cd"], polar["cm"], polar["ld"]):
            lines.append(f"{a},{cl},{cd},{cm},{ld}")
        csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 生成 OpenVSP .vsp3（应用到参考案例或独立预览）
    vsp3_path, vsp_note = build_airfoil_vsp3(
        final_af, dat_path, out_dir, case_vsp3=case_vsp3, logger=logger,
    )
    logger.status(vsp_note)
    if not _exported(vsp3_path, ".vsp3"):
        vsp3_path = None
        degradation.append("未生成有效的 OpenVSP .vsp3 模型")
    dat_ok = _exported(dat_path, ".dat")
    if not dat_ok:
        degradation.append("未生成有效的 .dat 翼型文件")
    xfoil_ok = None if quick else bool(final_polar_res.get("ok"))
    effective_conditions = {**cond, **(final_polar_res.get("conditions") or {})}
    if final_polar_res is not baseline_polar_res:
        warnings.extend(final_polar_res.get("warnings") or [])
    if xfoil_ok and any(not math.isclose(cond[k], v, abs_tol=1e-6)
                        for k, v in effective_conditions.items() if k in cond):
        degradation.append("XFOIL 使用调整后的工况求解，详见实际工况")
    props = final_af.properties()
    targets, target_note = _target_checks(req, props, baseline_af, ga_result)
    target_met = all(t["met"] for t in targets.values()) if targets else None
    if target_met is False:
        warnings.append(target_note)
    if fallback:
        target_met = False
    warnings.extend(degradation)
    reason = "；".join(degradation)
    summary_tail = target_note + (f"已降级：{reason}。" if reason else "")
    status = {
        "solver_ok": xfoil_ok,
        "degraded": bool(reason),
        "degraded_reason": reason,
        "target_met": target_met,
        "target_checks": targets,
        "changes": _changes(previous, inherited, final_af, effective_conditions),
        "llm_fields": llm_fields,
    }
    geometry = {
        "name": final_af.name, "source": source_desc, "props": props,
        "conditions": effective_conditions,
        # 保留原始折线和铰链，不重复插值，也无需信任结果中记录的外部路径。
        "coords": final_af.to_points(digits=15, smooth=False),
    }
    if quick:
        ok = dat_ok and bool(vsp3_path)
        summary = (
            f"翼型 {final_af.name} 正向快速建模{'完成' if ok else '失败'}："
            f"t/c={props['max_thickness']:.2%}，弯度={props['max_camber']:.2%}。"
            + ("已生成 .dat 与 .vsp3，可点击“导入OpenVSP”三维查看。" if ok else "")
            + summary_tail
        )
        result = {
            **status,
            "ok": ok,
            "domain": "airfoil",
            "mode": "forward",
            "quick_model_only": True,
            "report_path": None,
            "model_path": vsp3_path,
            "airfoil_dat_path": str(dat_path) if dat_ok else None,
            "summary": summary,
            "metrics": {"airfoil": geometry},
            "exports": {"airfoil_dat": str(dat_path) if dat_ok else None, "vsp3": vsp3_path},
            "warnings": warnings,
            "elapsed_s": round(time.time() - t0, 2),
        }
        (out_dir / "result.json").write_text(
            json.dumps(_sanitize_json(result), ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
        logger.status(summary)
        return result

    # 绘图与 Word 报告
    b_coords = baseline_af.to_points(n_pts=241) if (baseline_af is not None and baseline_af is not final_af) else None
    b_polar = (baseline_polar_res or {}).get("polar") if (baseline_af is not None and baseline_af is not final_af) else None
    b_props = baseline_af.properties() if (baseline_af is not None and baseline_af is not final_af) else None
    b_metrics = (baseline_polar_res or {}).get("metrics") if (baseline_af is not None and baseline_af is not final_af) else None

    figures = generate_airfoil_figures(
        final_af.to_points(n_pts=241), final_af.name, polar, out_dir / "figures",
        baseline_coords=b_coords,
        baseline_name=baseline_af.name if baseline_af else "基准",
        baseline_polar=b_polar,
        ga_history=(ga_result or {}).get("history"),
    )
    exports = {
        "airfoil_dat": str(dat_path),
        "vsp3": vsp3_path,
        "polar_csv": str(csv_path) if csv_path else None,
        "geometry_png": figures.get("geometry"),
        "polars_png": figures.get("polars"),
        "ga_png": figures.get("ga"),
    }
    report_path = out_dir / f"airfoil_report_{safe_name}.docx"
    generate_airfoil_report(
        report_path,
        {
            "name": final_af.name,
            "mode": mode,
            "prompt": prompt,
            "source": source_desc,
            "conditions": effective_conditions,
            "props": props,
            "target_note": target_note,
            "baseline_props": b_props,
            "metrics": (final_polar_res or {}).get("metrics") or {},
            "baseline_metrics": b_metrics,
            "candidates": candidates_summary,
            "ga": ga_result,
            "figures": figures,
            "exports": exports,
            "vsp_note": vsp_note,
            "warnings": warnings,
        },
        title=getattr(config, "title", None) or f"{final_af.name} 翼型设计分析报告",
    )

    m = (final_polar_res or {}).get("metrics") or {}
    if xfoil_ok:
        cm_txt = "缺失" if m.get("design_point_available") is False or m.get("cm_design") is None else m.get("cm_design")
        summary = (
            f"翼型 {final_af.name}（{mode}）完成：t/c={props['max_thickness']*100:.2f}%，"
            f"弯度={props['max_camber']*100:.2f}%，"
            f"(L/D)max={m.get('ld_max', '—')}，CLmax={m.get('cl_max', '—')}，"
            f"Cm@设计={cm_txt}。"
        )
    else:
        summary = (
            f"翼型 {final_af.name}（{mode}）几何已导出，但 XFOIL 气动求解失败："
            f"{(final_polar_res or {}).get('message') or '无有效极线数据'}。"
        )
    result = {
        **status,
        "ok": xfoil_ok and dat_ok,
        "domain": "airfoil",
        "mode": mode,
        "report_path": str(report_path),
        "model_path": vsp3_path,
        "airfoil_dat_path": str(dat_path),
        "summary": summary + summary_tail,
        "metrics": {
            "airfoil": {
                **geometry,
                "aero": m,
                "baseline_props": b_props,
                "baseline_aero": b_metrics,
                "candidates": candidates_summary,
                "ga": ga_result,
            },
        },
        "exports": exports,
        "warnings": warnings,
        "elapsed_s": round(time.time() - t0, 2),
    }
    (out_dir / "result.json").write_text(
        json.dumps(_sanitize_json(result), ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    logger.status(result["summary"])
    return result


__all__ = ["parse_airfoil_request", "build_airfoil_vsp3", "run_airfoil_design"]
