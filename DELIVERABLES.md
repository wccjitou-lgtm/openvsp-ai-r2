# OpenVSP AI V3.1 交付清单

**GitHub 开源仓库：** https://github.com/wccjitou-lgtm/openvsp-ai-r2

> 当前版本：`OpenVSP AI V3.1`（版本号 `V3.1`，Windows x64，主程序文件版本 `3.51.3.5`），2026-12-25 本地构建。

## V3.1 交付物

| 产物 | 大小 | SHA-256 |
|---|---:|---|
| [便携 ZIP](dist/OpenVSP-AI-V3.1-Portable.zip) · [校验文件](dist/OpenVSP-AI-V3.1-Portable.zip.sha256) | 137,042,639 字节 | `73508920b34a4d405f3ff773a8de09e0901c10d7205a72d1edd384545747509e` |
| [Windows 安装程序](dist/installer/OpenVSP-AI-V3.1-Setup.exe) · [校验文件](dist/installer/OpenVSP-AI-V3.1-Setup.exe.sha256) | 85,169,652 字节 | `5d42b5050889c151b7896d610a0bfb45e7fc7998dc284dec54c2a8af0a70dff5` |
| [便携版主程序](dist/OpenVSP-AI-V3.1/vsp.exe) | 20,168,192 字节 | `be596f0f63d09e6271ee1b534a02877ab19aa0d1816def11570e73249406f0ca` |

本版将软件名称与产品版本号统一更新为 **`OpenVSP AI V3.1`** / **`V3.1`**，完整保留 R3 对 [R2.3 功能审查与测试报告](docs/29-R2.3-功能审查与测试报告.md) 全部问题（B01–B04、H01–H08、C01–C06）及复审补充项的修复。详见 [V3.1 版本说明](docs/31-V3.1-版本说明.md) 与源码补丁 `patches/v3.1-ui.patch`。

安装器使用独立 AppId（`{A4D81F32-6B5C-4E9A-8D17-2F3C5E7B9031}`）与默认目录 `%LOCALAPPDATA%\Programs\OpenVSP AI V3.1`，新增严格等值归属保护的 `OPENVSP_V31_ROOT` / `OPENVSP_V31_VERSION`。

## V3.1 验证摘要

- VS 2022 x64 Release 编译 `vsp.exe`（`ProductName=OpenVSP AI V3.1`、`ProductVersion=V3.1`、`FileVersion=3.51.3.5`）、便携包与 Inno Setup 6.7.3 安装程序全部通过；ZIP CRC（5520 条目 / 0 错误）、`.sha256` 校验文件及 `package-manifest.json`（`OpenVSP AI V3.1` / `V3.1`）全部匹配，包内 `.pyc` 数量为 `0`。
- `ai/tests/test_r22_llm_contract.py`（含 `PRODUCT_VERSION == "V3.1"` 契约）：**25 passed in 1.55s**；内置 Python `--version` 输出 `OpenVSP AI V3.1 | ai_design_agent.py 1.5.0`。
- 通过 `explorer.exe` 启动便携版 `vsp.exe` 后持续运行，窗口标题显示 `OpenVSP AI V3.1     Unnamed.vsp3`。
- 未重跑整套 410 条 AI 回归、MCP 回归与实际安装/卸载流程（仅变更名称与版本号元数据及标题文案，核心逻辑与 R3 一致）。

---

## R3 历史交付记录

## R3 交付物

| 产物 | 大小 | SHA-256 |
|---|---:|---|
| [便携 ZIP](dist/OpenVSP-3.51.3-zh-CN-r3-Portable.zip) · [校验文件](dist/OpenVSP-3.51.3-zh-CN-r3-Portable.zip.sha256) | 137,130,020 字节 | `5596cfe686b12f466973d88a1443db51f2dc12eee29f168a021662a8042f06c8` |
| [Windows 安装程序](dist/installer/OpenVSP-AI-R3-Setup-3.51.3-r3.exe) · [校验文件](dist/installer/OpenVSP-AI-R3-Setup-3.51.3-r3.exe.sha256) | 85,164,994 字节 | `0baad359b86cf610c6087a83b3e13ca5457049c96b9ff321ef51505e4d50cf6a` |

本版完整修复 [R2.3 功能审查与测试报告](docs/29-R2.3-功能审查与测试报告.md) 中的全部问题（B01–B04、H01–H08、C01–C06）及复审补充项。详见 [R3 版本说明](docs/30-R3-版本说明.md) 与源码补丁 `patches/r3-ui.patch`、`patches/scripts/`。

安装器使用独立 AppId（`{8F6C2B41-7E9D-4A3B-B52C-1D4E6F809A33}`）与默认目录 `%LOCALAPPDATA%\Programs\OpenVSP AI R3`，所有注册表环境变量均受严格等值归属检查保护，不覆盖其他版本的自定义/复合值。

## R3 验证摘要

- VS 2022 x64 Release 编译 `vsp.exe`（`3.51.3.4` / `3.51.3-zh-CN-r3`）、便携版打包与 Inno Setup 6.7.3 安装程序编译全部通过；ZIP CRC（5519 条目 / 5178 文件）、`package-manifest.json` 全部哈希及 `.sha256` 校验文件匹配。
- AI 全量测试：409 通过 + 1 修复复测通过（含新增 `test_r3_review_fixes.py` 20 项回归，共 **410/410**）。
- 中文含空格路径解压的 R3 便携包实测：直接 `import openvsp` + 7 项依赖 + ASCII 暂存 `vspaero.exe` 通过；`vsp_airfoils` 5/5 通过（NumPy 2.5.4）；MCP `pytest` **40 passed, 5 skipped**；MCP `test_stdio.py --full` **25/25**；H06 中文输出返回真实 `.vsp3`、H07 保留 `E/Ew=inf` 的 0° 极线行并告警。
- 真实求解器端到端复现：B01（`op=ge, target_met=false`）、B02 `wing_max`（`infeasible`, `hard_fails=['req-ar', 'req_conflict_span_area_ar']`）、B02 `wing_eq`（`infeasible`, Word 显示 `= 5.00 m`）、B03 `angle4`（单点补算 `8.00°`, `L/D=72.45`）、H04 `flap20`（原始与导出均 401 点且 0 自交）、H08 GUI 实际点击“关闭”后外部更新的配置完好保留。
- 5 个原生样例脚本（`TestAll`、`VKTAirfoil`、`CpSlicer`、`VSPAERO_ActuatorDisk_CSGroup`、`VSPAERO_UnsteadyProp`）均已修复并实测 `EXIT=0`。

---

## R2.3 历史交付记录

> 历史版本：`OpenVSP-3.51.3-zh-CN-r2.3`，Windows x64，文件版本 `3.51.3.3`，2026-12-24 本地构建。

## R2.3 交付物

| 产物 | 大小 | SHA-256 |
|---|---:|---|
| [便携 ZIP](dist/OpenVSP-3.51.3-zh-CN-r2.3-Portable.zip) · [校验文件](dist/OpenVSP-3.51.3-zh-CN-r2.3-Portable.zip.sha256) | 137,125,014 字节 | `6b1e09de78822d8fcf2339d94529e78ceea1596946dab91f98976bcd757e8dab` |
| [Windows 安装程序](dist/installer/OpenVSP-AI-R2-Setup-3.51.3-r2.3.exe) · [校验文件](dist/installer/OpenVSP-AI-R2-Setup-3.51.3-r2.3.exe.sha256) | 85,137,723 字节 | `4a5cc6098373d3917abb17cc2274645f4e75241d6e32cbc5e4b8280d3de6d613` |
| [便携版主程序](dist/OpenVSP-3.51.3-zh-CN-r2.3/vsp.exe) | 20,160,000 字节 | `6f86858ae51b25fdba8760dd5717b5e4a0619b5dd13296f58ddeb0a1d14b3e3d` |

本版整合三领域模型接入、连续修改、约束保护及 Kimi 实测修复。参见[版本说明](docs/28-R2.3-版本说明.md)、[构建说明](docs/04-开发与构建说明.md)、[安装说明](docs/16-安装程序使用说明.md)和[源码补丁](patches/r2.3-ui.patch)。

安装器使用独立 AppId，默认路径为 `%LOCALAPPDATA%\Programs\OpenVSP AI R2.3`。R2 系列沿用相同用户设置目录；安装版会更新共享的 R2 与 MCP 路径。使用便携版需保留整个目录。

## R2.3 本轮验证

- VS 2022 Release 编译链接与 Inno Setup 安装程序编译通过。主程序及安装器的产品名、文件版本已核对；隔离设置目录启动主窗口和 AI 工作台，标题均显示 `OpenVSP AI R2.3`。
- AI 专项回归 251 项通过，涵盖三领域本机模拟模型接口、实际求解、参数继承、动画、配置及版本输出。包内 MCP `--full` 25 项通过。内置 Python 3.13.3 探测、中文路径下的 NACA 4415 离线求解、模型和 Word 报告验证通过。
- ZIP CRC、ZIP 和安装器 SHA-256、包内版本清单和源码一致性检查通过；`git apply --cached --check` 验证源码补丁可应用。原 R2.2 ZIP、主程序与安装器哈希未变。
- 未实际安装或卸载、未发布到远端、未重新调用付费服务，未重跑所有非相关用例。[Kimi 实测报告](docs/27-R2.2-Kimi真实模型付费测试与验收.md)记录的是本版所依据的前序候选版。

---

## R2.2 历史交付记录

以下为前序版本交付时的清单和验证结果，不代表本轮 R2.3 的测试数据。

> 历史版本：`OpenVSP-3.51.3-zh-CN-r2.2`  
> 交付日期：2026-12-24  
> 基座：OpenVSP 3.51.3 汉化版 R1（源码树 + R1 安装载荷）  
> 构建：Windows x64 / Visual Studio 2022 Release + Inno Setup 6.7.3

## 1. R2.2 独立发布产物

> 历史版本（`r2` / `r2.1` 便携目录、ZIP 及安装程序）已统一归档至 `dist/archive/` 与 `dist/archive/installer/`，历史构建日志已归档至 `logs/archive/`。R2.2 产物保留在原位置。

| 产物 | 路径 | 大小 / 校验 |
|---|---|---|
| 便携版（目录） | [`dist/OpenVSP-3.51.3-zh-CN-r2.2/`](dist/OpenVSP-3.51.3-zh-CN-r2.2) | 开箱即用；含新版 `vsp.exe`、嵌入式 Python 3.13、`ai/`、`mcp/`、`docs/`、OpenVSP Python API |
| 便携版（压缩包） | [`dist/OpenVSP-3.51.3-zh-CN-r2.2-Portable.zip`](dist/OpenVSP-3.51.3-zh-CN-r2.2-Portable.zip) | **130.6 MB**（较上轮 163.1 MB 瘦身 32.5 MB） |
| 便携版 SHA-256 | [`dist/OpenVSP-3.51.3-zh-CN-r2.2-Portable.zip.sha256`](dist/OpenVSP-3.51.3-zh-CN-r2.2-Portable.zip.sha256) | `182e67ef1eb70477e8c92340582b8989ad8e9c2e79f225f17fb81b51e8c77316` |
| Windows 安装程序 | [`dist/installer/OpenVSP-AI-R2-Setup-3.51.3-r2.2.exe`](dist/installer/OpenVSP-AI-R2-Setup-3.51.3-r2.2.exe) | **81.1 MB**（较上轮 91.0 MB 瘦身 9.9 MB；独立 AppId，默认安装目录 `%LOCALAPPDATA%\Programs\OpenVSP AI R2.2`） |
| 安装程序 SHA-256 | [`dist/installer/OpenVSP-AI-R2-Setup-3.51.3-r2.2.exe.sha256`](dist/installer/OpenVSP-AI-R2-Setup-3.51.3-r2.2.exe.sha256) | `b4b784d10282941a43de695384fe001931442a9960bc779c8ea949aac5731f4c` |
| `vsp.exe` SHA-256 | [`dist/OpenVSP-3.51.3-zh-CN-r2.2/vsp.exe`](dist/OpenVSP-3.51.3-zh-CN-r2.2/vsp.exe) | `617fc4ca95c065d1c456b8a5240ae8b27e76088476e4fb5dee1106f16771bb70`（与 `VERSION-R2.txt` / 编译产物 100% 一致） |
| 源码补丁与快照 | [`patches/r2.2-ui.patch`](patches/r2.2-ui.patch) / [`patches/source-changes/`](patches/source-changes) | C++ FLTK 源码变更快照与完整 unified diff |
| 打包 / 安装脚本 | [`scripts/package_r2.py`](scripts/package_r2.py) / [`installer/OpenVSP-AI-R2.iss`](installer/OpenVSP-AI-R2.iss) | 可重复构建干净隔离的 R2.2 发布包与安装程序 |

## 2. R2.2 审查优化要点

1. **AI 核心与物理/气动算法修复**
   - 修复 `tools.py` 缺失 `Path` 导入导致的螺旋桨/翼型工具 `NameError`，补齐 GA 最优参数 provenance。
   - 修复 `mission_sizing.py` 喷气/涡桨 Breguet TSFC 量级错误（修正 10×–25× 航时低估）。
   - 修复 `domain_router.py` 中文无空格正则边界与“电动螺旋桨无人机 / 无人机螺旋桨”双向修饰词消歧。
   - 统一 `criteria.py` 与 `dynamic_stability.py` 惯量估算口径；修正短周期、滚转时间常数、螺旋模态及舵面效率量纲；修复静不稳定 `det <= 0` 实特征根分支。
   - 修复 `contracts.py` 软建议项误降级硬约束通过结论、`requirements.py` `AR <= X` 与“最大翼展”上限一致性误报、`aero_corrections.py` 马赫数 0.25 形态因子跳变与串列翼重复计面积。
   - 修复 `vsp_bridge.py` 倒 V 尾负上反投影面积、原子写入翼型文件、`vspaero.exe` 可执行文件名校验与便携根目录自动发现。
   - 加固 `providers.py`（阻止元数据地址 SSRF、凭据 URL，跨源重定向自动剥离 `Authorization`、`ProviderError` 统一脱敏）与 `attachments.py`（ZIP 炸弹 100 MB / 1000 项限制、UNC 路径拒绝、附件上限对齐 GUI 为 20）。
2. **翼型工作室与螺旋桨工作室修复**
   - 翼型工作室：修正 XFOIL `vpar/n` 命令与 `quit`、Selig 翼型首行纯 ASCII 清洗、缓存键补齐 `design_alpha` 与深拷贝隔离、PARSEC 前缘半径系数与 GA 基线保护。
   - 螺旋桨工作室：修复内置翼型目录优先指向 `prop_airfoils/`（恢复 16/17 种内置桨叶翼型）、修复 `register_custom_airfoil` 传参顺序、`prop_report.py` 全部键名对齐、`vspaero_parser._to_float("Vinf")` 误判、去重 GA 双重校准、动画改用 ISA 高度大气密度。
3. **MCP 服务器与安装器加固**
   - `openvsp_mcp_server.py` 新增默认工作区路径沙箱（拒绝路径穿越与工作区外读写，支持 `OPENVSP_MCP_ALLOW_EXTERNAL_PATHS=1` 显式放行）、便携根目录自动发现、修正建模后掠角 2× 偏移、严格拒绝布尔 JSON-RPC `id`。
   - `install_mcp.py` 去除 `shell=True`、兼容 Python 3.10+、避免在未安装 DSH 时新建 `~/.dsh`。
4. **C++ FLTK 前端与打包/安装程序加固**
   - `AIDesignWindow.cpp`：模型列表拉取与 API Key 验证通过内置签名 Python `--provider-rpc` 异步执行（零 `WinHTTP` 依赖、无 `%TEMP%` 探测脚本落地、无 `CREATE_SUSPENDED`/`ResumeThread`，并内嵌标准 `VS_VERSION_INFO` 元数据以消除 Defender 误报）；新增 Win32 Job Object（退出主程序自动清理子进程，含 `RunCapture`）、`m_ProcessMutex`、请求代次号防竞态与 `Fl::awake` 返回值检查；`CreateProcessW` 后立即清除父进程 `OPENVSP_AI_API_KEY`；替换脆弱 JSON 查找为顶层深度解析并支持代理对/`\uXXXX`；`SaveSettings` 原子写入与 `SecureZeroMemory`。
   - `AIForwardPanels.cpp` 修复 UTF-8 截断、模态列表分栏对齐、倒 V 尾正负双向 2D/3D 预览、垂尾方向舵与来流矢量符号、动稳 RK4 自适应步进积分、动画帧包内存上限与 `AaCanvas2x` DIB 复用/`GdiplusShutdown`；并将 `AirfoilPreviewWidget` 升级为 **GDI+ 2× 超采样抗锯齿 + 向心 Catmull-Rom 样条屏幕空间加密平滑 + FLTK 1.4.2 HiDPI 原生直出（`BlitHiDpiToFltk` 同步提升整机 2D/3D 与螺旋桨 3D 预览清晰度）+ 精确刚性襟翼铰链分段 + 1:1 弦长网格/中弧线/最大厚度标尺/纯轮廓无内部填充（预览高度 184→228 px）**；`MainVSPScreen.cpp` 退出时清理 AI 子进程并清空悬空回调、导入前预校验文件。
   - `mcp/install_mcp.py` 已彻底删除遗留 `_run_cli_shell`（零 `shell=True`）；`mcp/openvsp_mcp_server.py` 新增 Windows Job Object 超时杀子进程树与 XML 控制字符过滤。
   - 便携包内随带 `mcp/tests/test_stdio.py` 与 `defusedxml`、剔除 `docs/_qa` 与 `validation/` 大型 `.adb`/`.stl` 产物、补齐 `patches/source-changes/MANIFEST.txt`（含 `GuiStartupOptions.*`、`main.cpp`、`common.cpp`、`Airfoil.cpp`、`Vehicle.cpp`）；安装脚本开启 `CloseApplications=yes`、大小写无关卸载检测及防覆盖全局 `OPENVSP_ROOT`。

## 3. R2.2 验证结果

| 验证项 | 结果 |
|---|---|
| VS2022 Release 编译 `vsp.exe` | **通过**（0 错误） |
| 开发树全量自动化测试（`ai/tests` + `mcp/tests`，含 R2.2 专项回归、安全与中文路径端到端测试） | **221 passed, 5 skipped, 0 failed**（含新增 `test_audit_fixes_r22.py` 9 项回归） |
| 开发树 MCP 全量测试（`mcp/tests/test_stdio.py --full`） | **25/25 实测验证** |
| 便携包哈希一致性（`build/vsp.exe` == `dist/r2.2/vsp.exe` == `VERSION-R2.txt`） | **100% 一致** |
| 便携包瘦身与完整性校验 | `docs` **10.5 MB**、`validation` **22.9 MB**、`ai` **120.2 MB**、`patches` **1.3 MB**；已剔除 `docs/_qa` 与 `validation/*.adb`；`patches/source-changes/MANIFEST.txt` 已生成；内置 Python `openpyxl.xml.DEFUSEDXML=True` |
| 便携包极端跨机实测（纯净 `PATH=System32` + 无 `OPENVSP_ROOT` + 中文安装路径 + 中文 `%TEMP%` + 中文含空格输出目录） | **全部通过**（`vsp.exe` 启动、AI 建模+VSPAERO+Word 报告、XFOIL 极曲线均 `ok=True`） |
| 便携包 `vsp.exe` 启动稳定性（`-no-preferences -no-update-check`） | **通过**（稳定运行无崩溃，窗口标题 `OpenVSP AI R2.2     Unnamed.vsp3`） |
| 便携包零环境变量 MCP 自测（清除 `OPENVSP_ROOT`，内置 `ai/python/python.exe`） | **25 tests OK（1.942 s，20 passed, 5 skipped）** |
| 便携包零环境变量 AI CLI 离线 E2E（清除 `OPENVSP_ROOT`，内置 `ai/python/python.exe`） | **通过**（6.8 s 生成 `.vsp3` + VSPAERO + 中文 `.docx` 报告，`ok=true`） |
| Inno Setup 6.7.3 R2.2 独立安装程序编译 | **通过**（`OpenVSP-AI-R2-Setup-3.51.3-r2.2.exe`，81.1 MB） |
| 版本隔离检查（`dist/` 与 `dist/installer/` 顶层） | **仅含 R2.2 产物**，历史 R2/R2.1 与 25 份旧日志均已隔离归档 |

## 4. 快速开始

- **便携版**：解压 `OpenVSP-3.51.3-zh-CN-r2.2-Portable.zip` 到任意路径，直接双击 `vsp.exe` 即可使用（内置 Python 3.13 与 OpenVSP Python API，无需额外配置环境变量）。
- **安装版**：运行 `OpenVSP-AI-R2-Setup-3.51.3-r2.2.exe` 安装到 `%LOCALAPPDATA%\Programs\OpenVSP AI R2.2`（与旧版 R2/R2.1 并存互不覆盖）。
- **MCP 自测**：在便携包或安装目录执行 `ai\python\python.exe mcp\tests\test_stdio.py`。

## 5. 许可与声明

基于 NASA OpenVSP（NOSA 1.3）的汉化修改版；修改声明见 `MODIFICATIONS.txt`、`patches/source-changes/` 与 `patches/r2.2-ui.patch`。随包 XFOIL 6.99 遵循 GPL-2.0（详见 `THIRD-PARTY-NOTICES.txt` 与 `ai/vendor/xfoil/LICENSE_XFOIL_GPL2.txt`）。本软件为社区修改版，不代表 NASA 或上游背书。
