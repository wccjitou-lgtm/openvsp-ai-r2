"""Build the OpenVSP AI V3.1 portable distribution.

Inputs:
  - R1 installed payload (baseline app files)
  - newly built vsp.exe from scripts/build_r2_gui.ps1
  - V3.1 ai/ + mcp/ + docs/ + patches/

Output:
  - dist/OpenVSP-AI-V3.1/ (portable folder)
  - corresponding -Portable.zip and SHA-256
"""
import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

R2 = Path(__file__).resolve().parents[1]
SRC = Path(r"D:\Zcoding\OpenVSP-3.51.3-win64\work\OpenVSP-3.51.3-src")
BASE_PAYLOAD = SRC / "work" / "windows-package" / "candidate03" / "payload"
PY_API_SRC = Path(r"D:\Zcoding\OpenVSP-3.51.3-win64\python")
NEW_EXE = R2 / "work" / "v3.1-build" / "vsp.exe"
NEW_VIEWER = SRC / "build" / "vsp" / "src" / "vsp_aero" / "Viewer" / "Release" / "vspviewer.exe"
APP_NAME = "OpenVSP AI V3.1"
VERSION = "V3.1"
DIST_NAME = "OpenVSP-AI-V3.1"
OVERLAY = R2 / "patches" / "source-changes"
PATCH_NAME = "v3.1-ui.patch"
BUILD_DATE = datetime.now().strftime("%Y-%m-%d")
DIST = Path(os.environ.get("OPENVSP_PACKAGE_DIST_DIR") or (R2 / "dist"))
STAGE = DIST / DIST_NAME
ZIP_BASE = DIST / f"{DIST_NAME}-Portable"

IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", "_scratch", ".pytest_cache",
    "*.pdb", "*.ilk", "*.obj", "*.lib", "*.exp",
    "offline_run", "*.log", "workspace", "*.tmp",
    "runs", "pdf_pages", "opt_plan_pages", "outputs", "data", "tests",
)

IGNORE_KEEP_TESTS = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", "_scratch", ".pytest_cache",
    "*.pdb", "*.ilk", "*.obj", "*.lib", "*.exp",
    "offline_run", "*.log", "workspace", "*.tmp",
    "runs", "pdf_pages", "opt_plan_pages", "outputs", "data",
)

IGNORE_DOCS = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", "_scratch", ".pytest_cache",
    "_qa", "pdf_pages", "opt_plan_pages", "*.tmp", "*.log", "~$*", "33-*",
)

IGNORE_VALIDATION = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", "_scratch", ".pytest_cache",
    "*.adb", "*.stl", "*.history", "*.vspgeom", "*.vkey", "*.csf",
    "*.tri", "*.fem", "*.log", "*.tmp", "runs", "outputs",
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_tree(src: Path, dst: Path, *, ignore=IGNORE) -> None:
    if not src.is_dir():
        print("WARN missing directory:", src)
        return
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=ignore)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def source_patch() -> str:
    """Keep base localization changes, but diff our overlay (including new files) against HEAD."""
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(SRC), *args], check=True, capture_output=True,
                              text=True, encoding="utf-8").stdout

    paths = (OVERLAY / "MANIFEST.txt").read_text(encoding="utf-8").splitlines()
    tracked = set(git("ls-files", "--", *paths).splitlines())
    parts = [git("diff", "--no-ext-diff", "HEAD", "--", "src/gui_and_draw", "src/vsp",
                 *(f":(exclude){p}" for p in paths))]
    for path in paths:
        old = git("show", f"HEAD:{path}") if path in tracked else ""
        new = (OVERLAY / path).read_text(encoding="utf-8")
        if old == new:
            continue
        parts.append(f"diff --git a/{path} b/{path}\n")
        if path not in tracked:
            parts.append("new file mode 100644\n")
        for line in difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                         f"a/{path}" if path in tracked else "/dev/null", f"b/{path}"):
            parts.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(parts)


def main() -> int:
    if not BASE_PAYLOAD.is_dir():
        print("ERROR: R1 payload not found:", BASE_PAYLOAD)
        return 2
    if not NEW_EXE.is_file():
        print("ERROR: new vsp.exe not found:", NEW_EXE)
        return 2
    if not NEW_VIEWER.is_file():
        print("ERROR: new vspviewer.exe not found:", NEW_VIEWER)
        return 2

    exe_bytes = NEW_EXE.read_bytes()
    if VERSION.encode("utf-16-le") not in exe_bytes or APP_NAME.encode("utf-16-le") not in exe_bytes:
        print("ERROR: unexpected vsp.exe version/name; run scripts/build_r2_gui.ps1 first")
        return 2
    if STAGE.exists() or Path(f"{ZIP_BASE}.zip").exists():
        print("ERROR: output already exists; archive the current build before repackaging")
        return 2
    patch = source_patch()
    DIST.mkdir(parents=True, exist_ok=True)

    print("1) copy R1 payload ->", STAGE)
    shutil.copytree(BASE_PAYLOAD, STAGE, dirs_exist_ok=True)

    print("2) overwrite vsp.exe / vspviewer.exe")
    shutil.copy2(NEW_EXE, STAGE / "vsp.exe")
    shutil.copy2(NEW_VIEWER, STAGE / "vspviewer.exe")

    print("2b) add OpenVSP Python API (needed by AI backend)")
    if PY_API_SRC.is_dir():
        for sub in ("openvsp", "degen_geom", "utilities", "vsp_airfoils"):
            source = PY_API_SRC / sub
            if not source.is_dir():
                continue
            target = STAGE / "python" / sub
            shutil.copytree(source, target, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("*.exe", "__pycache__", "*.pyc"))
        # openvsp.setup_vspaero_path()/CheckForVSPAERO() requires vspaero.exe +
        # vspviewer.exe + vsploads.exe in python/openvsp/openvsp; keep those small
        # copies so GetVSPAEROPath() and MCP solvers work from the portable package.
        api_bin_dir = PY_API_SRC / "openvsp" / "openvsp"
        for exe_name in ("vspaero.exe", "vsploads.exe"):
            exe_src = api_bin_dir / exe_name
            if exe_src.is_file():
                shutil.copy2(exe_src, STAGE / "python" / "openvsp" / "openvsp" / exe_name)
        # Keep the bundled Python API/viewer consistent with the fixed GUI build,
        # and copy MSVC/OpenMP runtime DLLs alongside vspaero.exe so clean PCs without
        # global VC++ Redistributable (including non-ASCII install paths) always launch.
        shutil.copy2(NEW_VIEWER, STAGE / "python" / "openvsp" / "openvsp" / "vspviewer.exe")
        for dll_p in STAGE.glob("*.dll"):
            shutil.copy2(dll_p, STAGE / "python" / "openvsp" / "openvsp" / dll_p.name)

        # H05: patch openvsp/__init__.py setup_vspaero_path() so non-ASCII install dirs
        # stage VSPAERO binaries into a pure-ASCII cache dir instead of failing/crashing.
        init_py = STAGE / "python" / "openvsp" / "openvsp" / "__init__.py"
        if init_py.is_file():
            init_txt = init_py.read_text(encoding="utf-8")
            old_setup = (
                "def setup_vspaero_path():\n"
                "    base_dir = os.path.dirname(__file__)\n"
                "    if  CheckForVSPAERO( base_dir ):\n"
                "        SetVSPAEROPath( base_dir )"
            )
            new_setup = (
                "def setup_vspaero_path():\n"
                "    base_dir = os.path.dirname(__file__)\n"
                "    if base_dir.isascii():\n"
                "        if CheckForVSPAERO(base_dir):\n"
                "            SetVSPAEROPath(base_dir)\n"
                "        return\n"
                "    import hashlib, shutil, tempfile\n"
                "    roots = []\n"
                "    tmp = tempfile.gettempdir()\n"
                "    if tmp.isascii():\n"
                "        roots.append(tmp)\n"
                "    for env_k in ('PUBLIC', 'ProgramData'):\n"
                "        val = os.environ.get(env_k, '')\n"
                "        if val and val.isascii():\n"
                "            roots.append(val)\n"
                "    roots.append(r'C:\\\\Temp')\n"
                "    tag = hashlib.sha256(base_dir.encode('utf-8')).hexdigest()[:10]\n"
                "    for r in roots:\n"
                "        try:\n"
                "            dst = os.path.join(r, 'openvsp_vspaero_bin', tag)\n"
                "            os.makedirs(dst, exist_ok=True)\n"
                "            for name in ('vspaero.exe', 'vspviewer.exe', 'vsploads.exe'):\n"
                "                src_f = os.path.join(base_dir, name)\n"
                "                dst_f = os.path.join(dst, name)\n"
                "                if os.path.isfile(src_f):\n"
                "                    if (not os.path.isfile(dst_f)\n"
                "                            or os.path.getsize(dst_f) != os.path.getsize(src_f)\n"
                "                            or int(os.path.getmtime(dst_f)) != int(os.path.getmtime(src_f))):\n"
                "                        shutil.copy2(src_f, dst_f)\n"
                "            for fn in os.listdir(base_dir):\n"
                "                if fn.lower().endswith('.dll'):\n"
                "                    sf = os.path.join(base_dir, fn)\n"
                "                    df = os.path.join(dst, fn)\n"
                "                    if os.path.isfile(sf) and not os.path.isfile(df):\n"
                "                        shutil.copy2(sf, df)\n"
                "            if dst.isascii() and CheckForVSPAERO(dst):\n"
                "                SetVSPAEROPath(dst)\n"
                "                return\n"
                "        except OSError:\n"
                "            continue"
            )
            init_norm = init_txt.replace("\r\n", "\n")
            if old_setup in init_norm:
                init_norm = init_norm.replace(old_setup, new_setup)
            else:
                print("WARN: setup_vspaero_path block not found in", init_py)
            # H06: serialize CheckForVSPAERO() across processes. Concurrent imports of the
            # openvsp module (GUI job + MCP + GA) crash with a native sharing violation
            # (exit 0xC0000409, "The process cannot access the file ...").
            old_call = (
                "if ignore_imports or not (load_facade or load_multi_facade):\n"
                "    setup_vspaero_path()\n"
            )
            new_call = (
                "def _vspaero_check_lock(timeout_s=90.0):\n"
                "    import tempfile, time\n"
                "    try:\n"
                "        fh = open(os.path.join(tempfile.gettempdir(), 'openvsp_check_vspaero.lock'), 'a+b')\n"
                "    except OSError:\n"
                "        return None\n"
                "    try:\n"
                "        import msvcrt\n"
                "    except ImportError:\n"
                "        return fh\n"
                "    deadline = time.time() + timeout_s\n"
                "    while True:\n"
                "        try:\n"
                "            fh.seek(0)\n"
                "            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)\n"
                "            return fh\n"
                "        except OSError:\n"
                "            if time.time() > deadline:\n"
                "                fh.close()\n"
                "                return None\n"
                "            time.sleep(0.05)\n"
                "\n\n"
                "def _vspaero_check_unlock(fh):\n"
                "    if fh is None:\n"
                "        return\n"
                "    try:\n"
                "        import msvcrt\n"
                "        fh.seek(0)\n"
                "        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)\n"
                "    except Exception:\n"
                "        pass\n"
                "    try:\n"
                "        fh.close()\n"
                "    except Exception:\n"
                "        pass\n"
                "\n\n"
                "if ignore_imports or not (load_facade or load_multi_facade):\n"
                "    _vsp_lock_fh = _vspaero_check_lock()\n"
                "    try:\n"
                "        setup_vspaero_path()\n"
                "    finally:\n"
                "        _vspaero_check_unlock(_vsp_lock_fh)\n"
                "        del _vsp_lock_fh\n"
            )
            if old_call in init_norm:
                init_norm = init_norm.replace(old_call, new_call)
            elif "_vspaero_check_lock" not in init_norm:
                print("WARN: setup_vspaero_path() call not found in", init_py)
            init_py.write_text(init_norm, encoding="utf-8", newline="\n")

        # C03: fix NumPy 2.x scalar conversion in vsp_airfoils.py (kulfanAirfoil)
        vsp_af_py = STAGE / "python" / "vsp_airfoils" / "vsp_airfoils" / "vsp_airfoils.py"
        if vsp_af_py.is_file():
            af_txt = vsp_af_py.read_text(encoding="utf-8").replace("\r\n", "\n")
            af_txt_new = af_txt.replace(
                "x[i] = 0.5 * (cos(zeta[i]) + 1)",
                "x[i] = 0.5 * (cos(float(np.asarray(zeta[i]).item())) + 1)",
            ).replace(
                "xl[i] = x[i]  # Lower surface x-coordinates",
                "xl[i] = float(np.asarray(x[i]).item())  # Lower surface x-coordinates",
            ).replace(
                "xu[i] = x[i + center_loc]  # Upper surface x-coordinates",
                "xu[i] = float(np.asarray(x[i + center_loc]).item())  # Upper surface x-coordinates",
            )
            if af_txt_new != af_txt:
                vsp_af_py.write_text(af_txt_new, encoding="utf-8", newline="\n")
            else:
                print("WARN: kulfanAirfoil scalar lines not found in", vsp_af_py)
    else:
        print("WARN Python API source missing:", PY_API_SRC)

    # C05: overlay patched native .vspscript samples
    patched_scripts = R2 / "patches" / "scripts"
    if patched_scripts.is_dir():
        stage_scripts = STAGE / "scripts"
        stage_scripts.mkdir(parents=True, exist_ok=True)
        for sp in patched_scripts.glob("*.vspscript"):
            shutil.copy2(sp, stage_scripts / sp.name)

    print("3) add ai/ mcp/ docs/ patches/")
    copy_tree(R2 / "ai", STAGE / "ai")
    copy_tree(R2 / "mcp", STAGE / "mcp", ignore=IGNORE_KEEP_TESTS)
    copy_tree(R2 / "docs", STAGE / "docs", ignore=IGNORE_DOCS)
    # 发布包只带轻量验证摘要（剔除 docs/_qa 截图与 validation 大体积 .adb/.stl 产物）
    VALIDATION_KEEP = ("reliable_design_v2", "layouts", "fuselage_styles",
                       "airfoil_auto_test")
    validate_stage = STAGE / "validation"
    validate_stage.mkdir(parents=True, exist_ok=True)
    for name in VALIDATION_KEEP:
        copy_tree(R2 / "validation" / name, validate_stage / name, ignore=IGNORE_VALIDATION)
    (STAGE / "patches").mkdir(exist_ok=True)
    for patch_name in ("fltk-1.4.2-font-enum-stack-overflow.patch",
                       "gui-language-safe-font-enum.patch"):
        patch_source = R2 / "patches" / patch_name
        if patch_source.is_file():
            shutil.copy2(patch_source, STAGE / "patches" / patch_name)

    copy_tree(OVERLAY, STAGE / "patches" / "source-changes", ignore=IGNORE_KEEP_TESTS)
    write_text(STAGE / "patches" / PATCH_NAME, patch)
    write_text(R2 / "patches" / PATCH_NAME, patch)

    # root-level docs / scripts
    print("4) write README / version / setup scripts")
    write_text(STAGE / "README-R2-zh-CN.txt", README_R2)
    shutil.copy2(R2 / "README.md", STAGE / "README.md")
    version_meta = {
        "product": APP_NAME,
        "version": VERSION,
        "base": "OpenVSP 3.51.3-zh-CN-r1",
        "date": BUILD_DATE,
        "changes": [
            "V3.1：软件名称与版本号统一更新为 OpenVSP AI V3.1 / V3.1（基于 R3 全部修复构建，详见 docs/30、docs/31）。",
            "V3.1 全功能实测修复：消除便携/安装版 openvsp/utilities 循环导入；为 CheckForVSPAERO 增加跨进程锁修复并发崩溃；修复翼型缓存并发写入竞争；修复继续修改翼展目标与相对修改词解析；增加 VSPAERO .stab 发散一致性校验与极曲线斜率降级；消除默认示例提示词与五类正向预设的失速/翼展需求冲突；跨电脑纯净安装兼容性加固（随附完整 VC++/OpenMP 运行库至非 ASCII 求解器缓存目录、支持只读安装目录自动切换可写工作区）。",
            "B01-B04：修复螺旋桨“不小于”反向解析、整机硬约束/冲突聚合与报告操作符、翼型设计迎角单点补算与排名校验、发散滚转特征根与时程方程一致。",
            "H01-H08：修复 GA tail_scale 双重相乘、连续修改 spec 丢失、螺旋桨马赫数海拔继承、后缘襟翼折返自交及导出一致、MCP 中文路径 ASCII 暂存、MCP 返回最终 model 路径、极线非有限附属列置空保留主指标、未修改窗口关闭覆盖并发配置。",
            "C01-C06：独立 AppId 与严格注册表环境变量归属保护、内置 Python degen_geom/utilities 路径与 MCP 提示修正、vsp_airfoils NumPy 2.x 兼容、移除不存在的 stlb 导出格式、修复 5 个原生样例脚本、更新 UI 截图脚本与 MCP 测试超时清理。",
        ],
        "python_api_bundled": (STAGE / "python" / "openvsp" / "openvsp" / "_vsp.pyd").is_file(),
        "vsp_exe_sha256": sha256(STAGE / "vsp.exe"),
        "vspviewer_exe_sha256": sha256(STAGE / "vspviewer.exe"),
        "ai_agent_sha256": sha256(STAGE / "ai" / "ai_design_agent.py"),
        "mcp_server_sha256": sha256(STAGE / "mcp" / "openvsp_mcp_server.py"),
    }
    write_text(STAGE / "VERSION-R2.txt", json.dumps(version_meta, ensure_ascii=False, indent=2))
    write_text(STAGE / "package-manifest.json", json.dumps(version_meta, ensure_ascii=False, indent=2))

    if (R2 / "docs" / "02-AI设计模块使用说明.md").is_file():
        shutil.copy2(R2 / "docs" / "02-AI设计模块使用说明.md",
                     STAGE / "AI设计模块使用说明.md")
    if (R2 / "docs" / "03-MCP服务器使用说明.md").is_file():
        shutil.copy2(R2 / "docs" / "03-MCP服务器使用说明.md",
                     STAGE / "MCP服务器使用说明.md")

    write_text(STAGE / "setup_ai_env.bat", SETUP_AI_ENV)

    modifications = STAGE / "MODIFICATIONS.txt"
    r1_text = modifications.read_text(encoding="utf-8", errors="replace") if modifications.is_file() else ""
    write_text(modifications, r1_text.rstrip() + "\n\n" + MODIFICATIONS_R2)

    notices = STAGE / "THIRD-PARTY-NOTICES.txt"
    notices_text = notices.read_text(encoding="utf-8", errors="replace") if notices.is_file() else ""
    if "XFOIL 6.99" not in notices_text:
        xfoil_notice = (
            "\n\nXFOIL 6.99 (ai/vendor/xfoil/xfoil.exe)\n"
            "  Author: Mark Drela & Harold Youngren (MIT)\n"
            "  License: GNU General Public License v2 (GPL-2.0)\n"
            "  Full license & source offer: ai/vendor/xfoil/LICENSE_XFOIL_GPL2.txt\n"
            "  Upstream source: https://web.mit.edu/drela/Public/web/xfoil/\n"
        )
        write_text(notices, (notices_text.rstrip() + xfoil_notice).lstrip() + "\n")

    print("5) zip ->", ZIP_BASE)
    zip_path = Path(str(ZIP_BASE) + ".zip")
    shutil.make_archive(str(ZIP_BASE), "zip", root_dir=str(DIST),
                        base_dir=STAGE.name)
    digest = sha256(zip_path)
    zip_name = f"{DIST_NAME}-Portable.zip"
    write_text(DIST / f"{zip_name}.sha256", f"{digest}  {zip_name}\n")
    size = zip_path.stat().st_size
    print(f"OK  {zip_path}  {size/1024/1024:.1f} MB  sha256={digest}")
    return 0


README_R2 = r"""OpenVSP AI V3.1（便携版）
==========================

一、这是什么
  OpenVSP AI V3.1（基于 OpenVSP 3.51.3 简体中文版与 R3 全部审查修复构建，详见 docs/30、docs/31）：
    - B01：螺旋桨“不小于/不要小于”等下限语义与最长完整词匹配修复；
    - B02：整机全部显式硬约束、运算符与已知冲突纳入最终判定，Word 报告按真实操作符展示；
    - B03：翼型设计迎角超扫角范围时单独补算，未收敛标为缺失，禁止用边界点冒充或混排；
    - B04：滚转模态时程积分使用有符号特征根，发散模态如实发散并标注告警；
    - H01-H08：修复 GA 尾翼双重缩放、连续修改字段丢失、螺旋桨马赫数海拔继承、襟翼自交与导出一致、MCP 中文路径与返回文件及极线非有限附属列、未修改窗口关闭覆盖并发配置；
    - C01-C06：安装器 V3.1 独立 AppId 与严格环境变量归属保护、内置 Python 路径完善、vsp_airfoils NumPy 2.x 修复、stlb 清单对齐、原生脚本修复、测试脚本加固。
    4. V3.1 文档（docs/）、源码补丁（patches/v3.1-ui.patch 与 patches/source-changes/）

二、快速开始
  1. 解压到任意英文或中文路径，直接运行 vsp.exe（无需配置 OPENVSP_ROOT 环境变量）
  2. 菜单栏打开“AI辅助 → AI 设计...”
  3. 选择服务商，填写 API Key，点“获取模型列表”
  4. 输入设计需求，点“开始设计”
  5. 完成后点“打开设计报告”（报告位于 文档\OpenVSP-R2\designs\<时间戳>\）

三、AI 后端 Python 依赖
  本便携包已内置 Python 3.13（ai\python\python.exe）、完整依赖及 OpenVSP Python API（python\openvsp），开箱即用。
  如需检查或使用系统 Python 3.13，可双击 setup_ai_env.bat。

四、无 Key / 离线
  未填写 API Key 时选择“离线运行”，使用内置规则设计流程，仍可生成模型、VSPAERO 结果与报告。
  使用自定义本机模型时，可填写 localhost、127.0.0.1 或 [::1] 的服务地址和模型名，无需云端 Key。

五、MCP 服务器
  见 MCP服务器使用说明.md；自测：
    ai\python\python.exe mcp\tests\test_stdio.py

六、许可与声明
  本项目基于 NASA OpenVSP（NOSA 1.3）的汉化修改版本；修改与分发声明见 MODIFICATIONS.txt。
  内置 XFOIL 6.99 遵循 GPL-2.0，详见 THIRD-PARTY-NOTICES.txt 与 ai\vendor\xfoil\LICENSE_XFOIL_GPL2.txt。
  本软件为社区修改版，不代表 NASA 或上游背书。仅供合法民用/科研用途。
"""

SETUP_AI_ENV = r"""@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ============================================
echo  OpenVSP AI V3.1 AI 后端环境检查
echo ============================================
set "PYTHON=%~dp0ai\python\python.exe"
if exist "%PYTHON%" goto verify
set "PYTHON="
for /f "delims=" %%P in ('where python 2^>nul') do (
  echo "%%P" | findstr /i "WindowsApps" >nul
  if errorlevel 1 if not defined PYTHON set "PYTHON=%%P"
)
if not defined PYTHON (
  echo [错误] 未找到 python.exe，也未找到内置运行时 ai\python\python.exe。
  echo        请安装 Python 3.13（64 位，勾选 Add python.exe to PATH），
  echo        或设置环境变量 OPENVSP_AI_PYTHON 指向真实 python.exe。
  pause
  exit /b 1
)
:verify
echo 使用解释器: "%PYTHON%"
"%PYTHON%" -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,13) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [提示] 当前解释器不是 Python 3.13（随包 OpenVSP Python API 为 cp313）。
  echo        请确认它不是 Microsoft Store 占位别名，或设置 OPENVSP_AI_PYTHON 指向 Python 3.13。
  pause
  exit /b 1
)
"%PYTHON%" -c "import numpy, docx, matplotlib, pypdf, openpyxl, PIL, defusedxml" >nul 2>nul
if errorlevel 1 (
  echo 正在安装 AI 依赖...
  "%PYTHON%" -m pip install -r "%~dp0ai\requirements.txt"
  if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络/代理。
    pause
    exit /b 1
  )
)
echo.
echo AI 后端环境可用。现在可以启动 vsp.exe 使用 AI 设计模块。
pause
"""

MODIFICATIONS_R2 = f"""OpenVSP AI V3.1 modified distribution
Date: {BUILD_DATE}

This Modification is derived, directly or indirectly, from Original Software
provided by NASA under the NASA Open Source Agreement 1.3. No government or
upstream endorsement is asserted.

V3.1 changes (relative to OpenVSP-3.51.3-zh-CN-r3, r2.3 and R1):
  - Updated software name and product version to OpenVSP AI V3.1 / V3.1.
  - Includes all blocker, high-risk, and compatibility fixes documented in
    docs/29-R2.3-功能审查与测试报告.md (B01-B04, H01-H08, C01-C06):
    longest-marker inequality parsing, full hard-constraint & conflict
    aggregation with exact operators, supplemental single-point XFOIL design
    alpha evaluation (no silent boundary clipping or mixed ranking), signed
    roll eigenvalue time-domain integration, single application of GA
    tail_scale, spec synchronization on sequential edits, inherited altitude
    for Mach conversion, self-intersection-free flap hinge geometry & unified
    export, ASCII VSPAERO staging for non-ASCII paths, final model path and
    finite-core polar parsing in MCP, dirty-tracked merge-on-save GUI config,
    strict installer env ownership, embedded python ._pth completeness,
    NumPy 2.x fix for vsp_airfoils, stlb removal, and native script fixes.

The corresponding modified source is supplied in patches/source-changes/,
patches/scripts/, and patches/v3.1-ui.patch. Preserve this notice,
THIRD-PARTY-NOTICES.txt, and the LICENSE when sharing this distribution.
"""


if __name__ == "__main__":
    sys.exit(main())
