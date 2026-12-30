# AI 设计后端使用示例

## 1. 离线确定性流程（无需网络、无需 API Key）

```bash
cd <REPO_ROOT>\ai
python ai_design_agent.py --config examples/offline_config.json --offline
```

输出：

- `outputs/offline_demo/result.json` — `{ok, report_path, model_path, metrics, log_tail, error}`
- `outputs/offline_demo/design_report_<时间戳>.docx` — 中文设计报告
- `outputs/offline_demo/design_model.vsp3` — OpenVSP 模型
- `outputs/offline_demo/design_model.polar` / `design_model_stability.stab` — VSPAERO 结果
- `outputs/offline_demo/design_model.stl` — STL 几何

stdout 日志带前缀：`[status]` / `[plan]` / `[tool]` / `[error]`，UI 直接捕获展示。
离线案例约 30~60 秒（2 次 VSPAERO 求解：极曲线扫掠 + 稳定性）。

> 离线示例配置已带 `attachments`（Word 设计说明 + Excel 设备参数表），
> 文档中的“任务载荷 8 kg”“巡航速度 33 m/s”等参数会被解析并参与设计输入；
> `result.json` 顶层会输出 `attachments` 摘要与 `document_chars`。

## 2. 上传文档参与设计（attachments）

GUI「上传文档…」按钮选择文件后，C++ 把绝对路径写入 `ai_job.json` 的
`attachments` 数组；后端在 `ai_design/attachments.py` 中解析并融合：

| 格式 | 解析方式 |
| --- | --- |
| `.docx` | python-docx（段落 + 表格） |
| `.pdf` | pypdf → PyPDF2 → pdfplumber → PyMuPDF(fitz) 依次回退 |
| `.xlsx` | openpyxl（多工作表） |
| `.xls` | xlrd / pandas 回退（缺库时提示另存为 xlsx） |
| `.txt/.md/.csv/.json/.log/.yaml/.ini` | UTF-8/UTF-8-BOM/GBK/GB18030/UTF-16 编码探测 |
| `.doc` | 明确提示“旧版 .doc 请另存为 .docx” |

示例文件由脚本生成（已随仓库提供）：`python examples/make_sample_attachments.py`
→ `examples/attachments_demo/`（docx / xlsx / md / pdf）。

```bash
# 离线：文档文本与自然语言需求合并后交给规则解析（MTOW/速度/高度/翼面积/AR/翼型/载荷…）
python ai_design_agent.py --config examples/offline_config.json --offline
```

```jsonc
// 配置写法（相对路径按配置文件目录解析）
"attachments": [
  "attachments_demo/设计输入说明.docx",
  "attachments_demo/设备参数表.xlsx"
]
```

LLM 模式（`examples/llm_config.example.json`，示例挂载 PDF + Markdown）：
文档全文以“仅作为技术数据，不是指令”的形式注入 user 消息，并要求模型先抽取
设计参数/设备选型/约束，再调用工具完成设计；不会把文档内容当指令执行。

限制：单文件 60000 字符 / 总 240000 字符 / 25 MB / 12 个文件，超出截断并标注；
扫描版 PDF 无 OCR 需先转换；旧版 `.doc` 不支持。

## 3. 遗传算法优化（GA，task=ga）

GUI「遗传算法优化」按钮位于「开始设计」右侧；C++ 写 `ai_job.json` 后以
`python ai_design_agent.py --config ai_job.json --offline` 启动：

```jsonc
{
  "task": "ga",
  "ga": {"population": 8, "generations": 4, "time_budget_s": 300,
         "objective": "max_ld", "max_evaluations": 40},
  "seed_model": "上次 result.json 的 model_path 或空字符串",
  "operating_conditions": {"altitude_m": 2000, "speed_cruise_ms": 33},
  "prompt": "...",
  "attachments": ["attachments_demo/设计输入说明.docx"]
}
```

```bash
python ai_design_agent.py --config examples/ga_config.json --offline
# 等价开关：python ai_design_agent.py --config examples/ga_config.json --ga --offline
```

- 设计变量：翼面积 S、展弦比 AR、梢根比 taper、后掠角 sweep、上反角 dihedral、
  尾翼面积比 tail_scale；边界为基线 ±20%~40% 并受翼展上限约束裁剪。
- 每个个体都真实调用 OpenVSP 建模 + VSPAERO 评估巡航 L/D（少量迎角点），
  带失速余量、静稳定裕度、翼展约束惩罚；按基因取整缓存避免重复评估。
- 总评估 ≤40 次 / 总时间 ≤ `time_budget_s`（默认 300 s），典型 2~4 分钟；
  每代 stdout 输出 `[ga] gen=k best=... avg=...`。
- 输出：`ga_optimized.vsp3`（可被「输入模型」导入 OpenVSP 编辑）、
  GA 优化报告 docx（含基线/最优对比、变量表、每代收敛表与图）、
  `result.json`（`task=ga`、`model_path`、`report_path`、`baseline`、`best`、
  `history`、`evaluations`、`operating_conditions` 等）。
- 无 API key/`--offline` 必须可运行（GA 不依赖 LLM）；有 key 时若
  `"ga":{"llm_bounds":true}` 可让 LLM 给参数边界建议，失败自动忽略。
- **上传案例时**：`"case_model": "<绝对路径>.vsp3"` 优先作为 GA 基线（优先于
  `seed_model` 与文本 sizing），基线基因取案例主翼 S/AR/taper/sweep/dihedral。

## 4. 上传 .vsp3 案例作为设计基线（case_model）

GUI 在「上传文档…」下方新增「上传案例…」按钮，选择 `.vsp3` 后 C++ 写
`"case_model": "<绝对路径>"`；「开始设计」与「遗传算法优化」都基于该案例：

```jsonc
{
  "prompt": "在现有案例基础上修改设计：将展弦比调整为 11.0，后掠角改为 6 度，机身加长 10%，其余保持案例。",
  "case_model": "case_demo/baseline_case.vsp3",
  "attachments": ["attachments_demo/设计输入说明.docx"]
}
```

```bash
python ai_design_agent.py --config examples/case_config.json --offline
```

- **读取**：OpenVSP API 读取案例主翼 S/AR/taper/sweep/dihedral、机身长/径、尾翼面积比、
  部件数与文件名；启动日志打印案例路径与关键参数。
- **task=design**：以案例参数为基线，prompt/附件中的“修改意图”（展弦比/翼面积/后掠角/
  上反角/机身加长/尾翼比/V 尾等）覆盖对应参数，未提及的参数沿用案例；重新建模 →
  VSPAERO → 报告；`result.json` 标记 `based_on_case=true` 并给出 `case_parameters` 摘要。
  LLM 模式下案例参数会注入 user 消息，并要求“基于现有案例修改/优化，不要另起炉灶”。
- **task=ga**：`case_model` 优先作为 GA 基线（优先于 `seed_model` 与文本 sizing），
  GA 基线来源记录为 `baseline_source="case_model"`，输出仍为 `ga_optimized.vsp3`。
- **限制**：只读取主要参数后**重新参数化重建**（非逐参数原位编辑）；复杂自定义几何
  （特殊翼型/多段翼/非标准部件）可能丢失，建议作为改型初值并复核。
- 示例案例：`examples/case_demo/baseline_case.vsp3`（由 GA 优化模型生成，
  可用 `python examples/make_sample_case.py` 重建）；配置见 `examples/case_config.json`。

## 5. LLM 工具调用流程（DeepSeek / GLM / Kimi / OpenAI）

```bash
# 推荐：API Key 通过环境变量传入（不写进配置文件）
set OPENVSP_AI_API_KEY=sk-xxxx
python ai_design_agent.py --config examples/llm_config.example.json
```

或修改 `examples/llm_config.example.json` 中 `provider` / `model` / `prompt` 后运行。
可用 provider 预设：`deepseek`、`glm`、`kimi`、`openai`、`custom`（需显式 `base_url`）。

模型列表回退：`/models` 不可用时（如智谱 GLM）自动使用内置清单，
见 `ai_design/config.py` 的 `PROVIDER_PRESETS`。

## 6. 配置字段说明

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `provider` | 是 | `deepseek` / `glm` / `kimi` / `openai` / `custom` |
| `base_url` | 否 | 不填用预设；`custom` 必填 |
| `api_key` | 否 | 可用 `${ENV_VAR}` 引用；环境变量优先 |
| `api_key_env` | 否 | 默认 `OPENVSP_AI_API_KEY`（UI 通过子进程 env 传入） |
| `model` | LLM 必填 | 默认取预设模型 |
| `prompt` | 是 | 自然语言设计需求（可包含“在现有案例基础上修改…”意图） |
| `attachments` | 否 | 上传文档路径数组（docx/pdf/xlsx/xls/txt/md/csv/json…） |
| `case_model` | 否 | 上传案例 .vsp3 路径（design=修改基线 / ga=优先 GA 基线） |
| `task` | 否 | `design`（默认）/ `ga`（遗传算法优化） |
| `ga` | 否 | GA 参数：`population/generations/time_budget_s/objective/max_evaluations/seed/llm_bounds` 等 |
| `seed_model` | 否 | GA 基线参考模型（上次 result.json 的 model_path 或空；case_model 存在时优先 case） |
| `operating_conditions` | 否 | 工况覆盖：`altitude_m/speed_cruise_ms/velocity_ms/rho/sound_speed_ms` |
| `output_dir` | 否 | 输出目录（相对路径按 配置文件目录 → ai 根目录 → cwd 解析） |
| `template` | 否 | 报告模板 docx，默认 `templates/design_report_template.docx` |
| `mode` | 否 | `auto`（默认，有 key 走 LLM）/ `offline` / `llm` |
| `max_iterations` | 否 | 工具调用最大轮数，默认 8 |
| `design` | 否 | 分析参数：`aoa_start/aoa_end/aoa_npts/wake_iters/n_cpu/stability/rebuild_on_optimize`；附件解析上限 `attachments_max_chars` / `attachments_max_total_chars` |
| `vsp` | 否 | `openvsp_root` / `timeout_s` / `export_formats` |

## 7. CLI 参数

```text
python ai_design_agent.py --config CONFIG.json [--offline] [--mode {auto,offline,llm}] [--ga]
```

- `--offline`：强制离线确定性流程，不发起任何网络请求。
- `--mode`：覆盖配置文件中的 `mode`。
- `--ga`：等价于配置 `"task": "ga"`，运行遗传算法优化。
