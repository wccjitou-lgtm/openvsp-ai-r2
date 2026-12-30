# OpenVSP AI V3.1

**OpenVSP 3.51.3 简体中文 · 自然语言驱动的飞行器设计工作台**

> 研究型、概念设计辅助工具，不是适航、结构强度、飞行放行或试飞工具。所有气动、稳性与工程结论必须经过独立验证。

本项目基于 **NASA OpenVSP 3.51.3** 开源内核衍生扩展，在全中文界面中整合自然语言 AI 设计与三大嵌入式正向设计工作台：

- **整机设计（Aircraft）**：自然语言需求解析 / 连续对话修改 / 常规·飞翼·鸭翼·串列翼四布局 → 参数化建模 → **VSPAERO** 真实气动与静稳定性分析 → **动稳定性与受迫扰动时程响应** → 遗传算法优化 → 中文 Word 设计报告。
- **螺旋桨设计（Propeller）**：参数化正向设计、17 种内置桨叶翼型、BEMT 求解与优化、原生 **3D 旋转与螺旋尾迹动画播放器**。
- **翼型设计（Airfoil）**：翼型库筛选（`ai/assets/airfoils_uiuc/`）、PARSEC-GA 优化、无折返自交后缘襟翼修型、**XFOIL** 真实极曲线分析（越界设计迎角自动单点补算）。
- **工程诚实契约**：大模型只负责需求理解与建议，不虚构气动指标；显式硬约束、运算符与需求冲突逐条真实判定，发散滚转如实告警，缺失点不混排冒充。
- **开箱即用与多模型支持**：Windows 发布包内置 Python 3.13、OpenVSP Python API 与 XFOIL 6.99；支持离线规则流程、本地 OpenAI 兼容端点（`localhost` / `127.0.0.1` / `[::1]`）及 DeepSeek / GLM / Kimi / OpenAI 等云端 API。
- **MCP 服务器（`mcp/`）**：stdio JSON-RPC 2.0，内置工作区路径沙箱与中文含空格路径 ASCII 暂存，支持接入 Codex / Claude Code / Kimi / ZCode / DSH 等外部 Agent。

![四布局设计结果](docs/images/fig_layout_four_layouts.png)

## V3.1 主要更新

详见 [V3.1 版本说明](docs/31-V3.1-版本说明.md) 与 [R3 版本说明](docs/30-R3-版本说明.md)：

- **品牌与版本统一**：软件名称与产品版本号统一更新为 **`OpenVSP AI V3.1`** / **`V3.1`**（主程序文件版本 `3.51.3.5`，AI 后端版本 `1.5.0`，MCP 服务版本 `0.1.0`）。
- **完整包含 R3 全部审查修复（B01–B04、H01–H08、C01–C06）**：
  - 修复螺旋桨“不小于/不要小于”语义反转；
  - 全部显式硬约束、运算符与已知冲突纳入整机最终判定，Word 报告按真实符号展示；
  - 翼型越界设计迎角自动单点补算，未收敛标为缺失，禁止混排冒充；
  - 滚转模态时程积分改用有符号特征根，发散如实发散并告警；
  - 修复 GA `tail_scale` 双重相乘、连续修改 `spec` 丢失、螺旋桨马赫数海拔继承、襟翼折返自交及导出一致；
  - 修复 MCP 中文路径 VSPAERO ASCII 暂存、最终 `.vsp3` 路径返回、极线非有限附属列置空保留主指标、GUI 未修改关闭覆盖并发配置；
  - 安装器独立 AppId 与严格等值环境变量归属保护、内置 Python 路径补齐、`vsp_airfoils` NumPy 2.x 兼容、移除不存在的 `stlb` 格式及 5 个原生样例脚本修复。

> 本 Git 仓库仅包含源码覆盖层、AI/MCP 后端、脚本、轻量化文档与翼型坐标数据，**不包含** OpenVSP 二进制、`xfoil.exe`、嵌入式 `ai/python/` 运行时、任何 API Key、用户附件或商业 Profili 数据库。完整可运行便携版 / 安装程序请从本地构建或发布包获取（见 [DELIVERABLES.md](DELIVERABLES.md)）。

## 目录结构

```text
ai/                       AI 设计后端（Python）
  ai_design/              核心模块、airfoil_studio、propeller_studio、动稳定性与契约
  assets/                 内置翼型坐标库（airfoils_uiuc / prop_airfoils）
  examples/               示例配置与演示附件
  templates/              Word 报告模板
  tests/                  自动化回归测试（410+）
  vendor/xfoil/           XFOIL GPL-2.0 许可声明（可执行文件仅随发布包分发）
  ai_design_agent.py      CLI 入口
mcp/                      MCP stdio 服务器、安装脚本与测试
patches/                  OpenVSP 3.51.3 GUI 补丁、源码快照与修补样例脚本
installer/                Inno Setup 6 安装程序脚本
docs/                     架构、使用、构建、审查报告与版本说明
examples/                 顶层离线配置示例
scripts/                  GUI 构建、便携打包、安装器与仓库工具脚本
validation/               轻量验证摘要与四布局截图
```

## 快速开始（源码 / 无 GUI）

```powershell
git clone https://github.com/wccjitou-lgtm/openvsp-ai-r2.git
cd openvsp-ai-r2
py -3.13 -m pip install -r ai/requirements.txt
$env:OPENVSP_ROOT = "C:\OpenVSP-3.51.3-win64"
py -3.13 ai/ai_design_agent.py --offline --config examples\offline_config.json
```

离线模式不需要 API Key。API Key 仅在本机 Windows DPAPI 配置中使用，绝不写入仓库。

## 构建 GUI、便携包与安装程序

在已具备 VS 2022 x64 Release OpenVSP 3.51.3 基础构建的开发环境中：

```powershell
.\scripts\build_r2_gui.ps1
py -3.13 .\scripts\package_r2.py
.\installer\build_installer.ps1
# 产物：
#   dist\OpenVSP-AI-V3.1-Portable.zip
#   dist\installer\OpenVSP-AI-V3.1-Setup.exe
```

安装程序使用独立 `AppId`（`{A4D81F32-6B5C-4E9A-8D17-2F3C5E7B9031}`）、默认目录 `%LOCALAPPDATA%\Programs\OpenVSP AI V3.1`，新增严格归属保护的 `OPENVSP_V31_ROOT` / `OPENVSP_V31_VERSION` 环境变量，不覆盖其他版本的自定义或复合值。

## MCP 服务器

```powershell
py -3.13 mcp\install_mcp.py --print-command
py -3.13 mcp\tests\test_stdio.py
```

详情见 [docs/03-MCP服务器使用说明.md](docs/03-MCP服务器使用说明.md)。

## 文档索引

- [DELIVERABLES.md](DELIVERABLES.md)：V3.1 及历史版本交付清单与校验哈希
- [docs/31-V3.1-版本说明.md](docs/31-V3.1-版本说明.md)：V3.1 版本信息与变更
- [docs/30-R3-版本说明.md](docs/30-R3-版本说明.md)：R3 审查问题修复汇总
- [docs/29-R2.3-功能审查与测试报告.md](docs/29-R2.3-功能审查与测试报告.md)：R2.3 全量功能审查报告
- [docs/02-AI设计模块使用说明.md](docs/02-AI设计模块使用说明.md)：AI 设计模块与 Key 安全
- [docs/03-MCP服务器使用说明.md](docs/03-MCP服务器使用说明.md)：MCP 配置与工具清单
- [docs/04-开发与构建说明.md](docs/04-开发与构建说明.md)：源码构建说明

## 数据与隐私

- 不提交 API Key、`ai_ui.cfg`、`settings.ini`、DPAPI 密文、用户附件或运行输出；
- 不提交 Profili 商业数据库或本地缓存；
- 不提交 OpenVSP / XFOIL / 嵌入式 Python 等大体积二进制；
- 便携版与安装程序通过独立发布渠道（本地构建或 GitHub Release）分发。

## 许可

- OpenVSP 相关源码/补丁：NASA Open Source Agreement 1.3，见 [LICENSE](LICENSE)；
- 本仓库原创 AI / MCP / 文档 / 脚本：MIT，见 [LICENSE-AI](LICENSE-AI)；
- 随发布包提供的 XFOIL 6.99 遵循 GPL-2.0（见 [ai/vendor/xfoil/LICENSE_XFOIL_GPL2.txt](ai/vendor/xfoil/LICENSE_XFOIL_GPL2.txt)），不包含在本 Git 源码树中；
- 组合分发时以各组件许可和 [NOTICE.md](NOTICE.md) 为准。

## 免责声明

本项目为社区衍生修改版，不代表 NASA 或 OpenVSP 上游背书。VSPAERO / XFOIL 均为中低阶分析方法，不能替代高保真 CFD、风洞、结构分析、适航认证或试飞。使用者对任何工程结论负责。
