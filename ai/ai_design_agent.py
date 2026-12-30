#!/usr/bin/env python
"""AI 无人机设计后端 CLI（OpenVSP R2）。

用法::

    python ai_design_agent.py --config examples/offline_config.json --offline
    python ai_design_agent.py --config my_llm_config.json

行为
----
- 读取 JSON 配置（provider / base_url / api_key / model / prompt / output_dir /
  template / mode / max_iterations）。
- stdout 逐行输出带前缀日志：``[status]`` / ``[tool]`` / ``[plan]`` / ``[error]``
  （UI 直接捕获 stdout 展示）。
- 结束后写 ``output_dir/result.json``::

      {"ok": bool, "report_path": str, "model_path": str,
       "metrics": {...}, "log_tail": [...], "error": str | null}

- API Key 可通过环境变量 ``OPENVSP_AI_API_KEY`` 注入（UI 子进程传入，不写配置
  文件）；环境变量优先于配置里的 ``api_key`` 字段。日志中只出现掩码。

退出码：0 = 成功（ok=true），1 = 失败。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from ai_design import PRODUCT_VERSION, __version__ as VERSION


def run_probe() -> int:
    """输出运行时与依赖自检摘要（无需向 %TEMP% 释放临时自检脚本）。"""
    import importlib.util

    mods = ["numpy", "docx", "matplotlib", "pypdf", "openpyxl", "six"]
    missing = [m for m in mods if importlib.util.find_spec(m) is None]
    print("PROBE_VERSION=" + ".".join(map(str, sys.version_info[:3])), flush=True)
    print("PROBE_EXECUTABLE=" + sys.executable, flush=True)
    print("PROBE_MISSING=" + ",".join(missing), flush=True)
    print("PROBE_VSP_API=" + ("1" if importlib.util.find_spec("openvsp") is not None else "0"),
          flush=True)
    return 0


def run_provider_rpc() -> int:
    """由带官方签名的嵌入式 Python 执行 LLM /models 与连通性校验（stdin/stdout JSON）。"""
    from ai_design import providers

    try:
        raw = sys.stdin.buffer.read(256 * 1024).decode("utf-8", errors="replace").strip()
        req = json.loads(raw) if raw else {}
        if not isinstance(req, dict):
            raise ValueError("请求体必须是 JSON 对象")
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"RPC 请求解析失败: {exc}"}, ensure_ascii=False),
              flush=True)
        return 1

    action = str(req.get("action") or "").strip()
    base_url = str(req.get("base_url") or "").strip()
    api_key = str(req.get("api_key") or os.environ.get("OPENVSP_AI_API_KEY") or "")
    try:
        timeout = float(req.get("timeout") or 15.0)
    except (TypeError, ValueError):
        timeout = 15.0
    timeout = max(3.0, min(timeout, 60.0))

    try:
        if action == "list_models":
            models = providers.list_models(base_url, api_key, timeout=timeout, max_attempts=1)
            items = [{"id": m} for m in models]
            print(json.dumps({"ok": True, "data": items}, ensure_ascii=False), flush=True)
            return 0
        if action == "verify_key":
            model = str(req.get("model") or "").strip()
            if not model:
                print(json.dumps({"ok": False, "error": "未选择模型。"}, ensure_ascii=False),
                      flush=True)
                return 1
            resp = providers.chat(
                base_url,
                api_key,
                model,
                messages=[{"role": "user", "content": "ping"}],
                max_tokens=8,
                timeout=timeout,
                max_attempts=1,
            )
            print(json.dumps({"ok": True, "model": str(resp.get("model") or model)},
                             ensure_ascii=False), flush=True)
            return 0
        print(json.dumps({"ok": False, "error": f"未知 RPC 动作: {action}"}, ensure_ascii=False),
              flush=True)
        return 1
    except providers.ProviderError as exc:
        print(json.dumps({
            "ok": False,
            "error": str(exc),
            "status_code": exc.status_code,
            "kind": exc.kind,
        }, ensure_ascii=False), flush=True)
        return 1
    except Exception as exc:
        msg = providers._redact(f"{type(exc).__name__}: {exc}", api_key)
        print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False), flush=True)
        return 1


def _reconfigure_stdout() -> None:
    """管道/重定向下强制 UTF-8，避免 Windows 代码页导致中文日志乱码或异常。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ai_design_agent.py",
        description="OpenVSP R2 AI 无人机设计后端（OpenVSP + VSPAERO + 可选 LLM）",
    )
    parser.add_argument("--config", required=False, default=None, metavar="CONFIG.json",
                        help="设计任务配置文件（JSON）")
    parser.add_argument("--probe", action="store_true",
                        help="输出 Python 运行时与依赖自检摘要并退出")
    parser.add_argument("--provider-rpc", action="store_true",
                        help="从 stdin 读取单次服务商请求 JSON（list_models / verify_key）并输出 JSON")
    parser.add_argument("--offline", action="store_true",
                        help="强制离线确定性流程（不调用任何网络服务）")
    parser.add_argument("--mode", choices=["auto", "offline", "llm"], default=None,
                        help="覆盖配置文件中的 mode")
    task_group = parser.add_mutually_exclusive_group()
    task_group.add_argument("--ga", action="store_true",
                            help="等价于 task=ga：运行遗传算法优化（需 --offline 或可离线运行）")
    task_group.add_argument("--forward", action="store_true",
                            help="等价于 task=forward：运行参数化正向设计（不调用大模型）")
    task_group.add_argument("--dynamics", action="store_true",
                            help="等价于 task=dynamics：运行高保真 VSPAERO 动稳定性与操纵性分析")
    parser.add_argument("--domain", choices=["auto", "aircraft", "propeller", "airfoil"],
                        default=None, help="覆盖配置文件中的设计领域（auto/aircraft/propeller/airfoil）")
    parser.add_argument("--version", action="version", version=f"OpenVSP AI {PRODUCT_VERSION} | %(prog)s {VERSION}")
    return parser


def write_result(output_dir: Path, result: dict) -> Path:
    """把运行结果写入 output_dir/result.json（保证可被 UI 解析）。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "ok": bool(result.get("ok")),
        "report_path": result.get("report_path"),
        "model_path": result.get("model_path"),
        "metrics": result.get("metrics"),
        "log_tail": result.get("log_tail") or [],
        "error": result.get("error"),
        # 额外信息（UI 可选用）
        "mode": result.get("mode"),
        "requested_mode": result.get("requested_mode"),
        "effective_mode": result.get("effective_mode"),
        "config": result.get("config"),
        "output_dir": result.get("output_dir", str(output_dir)),
        "llm_called": bool(result.get("llm_called")),
        "llm_calls": result.get("llm_calls", 0),
        "llm_fields": result.get("llm_fields") or [],
        "llm_summary": result.get("llm_summary"),
        "solver_ok": result.get("solver_ok"),
        "target_met": result.get("target_met"),
        "target_checks": result.get("target_checks") or {},
        "changes": result.get("changes") or {},
        "warnings": result.get("warnings") or [],
        "elapsed_s": result.get("elapsed_s"),
        "exports": result.get("exports"),
        "summary": result.get("summary"),
        "tool_calls": result.get("tool_calls"),
        "iterations": result.get("iterations"),
        "degraded": bool(result.get("degraded")),
        "degraded_reason": result.get("degraded_reason") or "",
        "provider": result.get("provider"),
        "model": result.get("model"),
        "design_decision": result.get("design_decision"),
        "mission_sizing": result.get("mission_sizing"),
        "layout_comparison": result.get("layout_comparison"),
        # 上传附件解析摘要（GUI「上传文档…」功能）
        "attachments": result.get("attachments") or [],
        "document_chars": result.get("document_chars") or 0,
        "attachment_count": result.get("attachment_count") or 0,
        "attachment_ok_count": result.get("attachment_ok_count") or 0,
        # 上传案例 .vsp3 基线（GUI「上传案例…」功能）
        "case_model": result.get("case_model"),
        "based_on_case": bool(result.get("based_on_case")),
        "case_parameters": result.get("case_parameters"),
        "case_applied": result.get("case_applied"),
        # GA 优化任务（task=ga）与多领域扩展字段
        "task": result.get("task") or "design",
        "domain": result.get("domain") or "aircraft",
        "forward_params": result.get("forward_params"),
        "dynamics_params": result.get("dynamics_params"),
        "dynamics_ui_path": result.get("dynamics_ui_path"),
        "dynamics_csv_path": result.get("dynamics_csv_path"),
        "dynamics_md_path": result.get("dynamics_md_path"),
        "dynamics_json_path": result.get("dynamics_json_path"),
        "animation_mp4_path": result.get("animation_mp4_path"),
        "animation_gif_path": result.get("animation_gif_path"),
        "animation_cover_path": result.get("animation_cover_path"),
        "animation_frames_dir": result.get("animation_frames_dir"),
        "quick_model_only": bool(result.get("quick_model_only")),
        "airfoil_dat_path": result.get("airfoil_dat_path"),
        "modify": bool(result.get("modify")),
        "parent_model": result.get("parent_model"),
        "parent_result": result.get("parent_result"),
        "baseline": result.get("baseline"),
        "best": result.get("best"),
        "pareto_front": result.get("pareto_front"),
        "history": result.get("history"),
        "evaluations": result.get("evaluations"),
        "operating_conditions": result.get("operating_conditions"),
        "ga_config": result.get("ga_config"),
        "improvement_ratio": result.get("improvement_ratio"),
        "seed_model": result.get("seed_model"),
        "baseline_source": result.get("baseline_source"),
        "evaluation_count": result.get("evaluation_count"),
        "generations_run": result.get("generations_run"),
        "bounds": result.get("bounds"),
        "version": VERSION,
        "product_version": PRODUCT_VERSION,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    target = output_dir / "result.json"
    tmp_target = output_dir / f".result.{os.getpid()}.tmp"
    try:
        tmp_target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                              encoding="utf-8")
        os.replace(tmp_target, target)
    finally:
        if tmp_target.exists():
            try:
                tmp_target.unlink()
            except OSError:
                pass
    return target


def _cleanup_old_temp_dirs(max_age_s: float = 24 * 3600.0) -> None:
    """启动时轻量清理 %TEMP% 下超过 24 小时未修改的 OpenVSP_R2_* 临时目录（尽力而为）。"""
    import shutil
    import tempfile

    try:
        tmp_root = Path(tempfile.gettempdir())
        if not tmp_root.is_dir():
            return
        now = time.time()
        for entry in tmp_root.iterdir():
            if not entry.is_dir() or not entry.name.lower().startswith("openvsp_r2_"):
                continue
            try:
                if (now - entry.stat().st_mtime) > max_age_s:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    _reconfigure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.probe:
        return run_probe()
    if args.provider_rpc:
        return run_provider_rpc()
    if not args.config:
        parser.error("the following arguments are required: --config")
    _cleanup_old_temp_dirs()

    from ai_design.agent import DesignAgent
    from ai_design.config import ConfigError, load_config
    from ai_design.logging_util import Logger
    from ai_design.vsp_bridge import VSPError

    started = time.time()
    logger: Logger | None = None
    agent: DesignAgent | None = None
    output_dir: Path | None = None
    result: dict = {"ok": False, "report_path": None, "model_path": None,
                    "metrics": None, "log_tail": [], "error": None}
    try:
        task_flag = ("ga" if args.ga
                     else ("forward" if args.forward
                           else ("dynamics" if args.dynamics else None)))
        config = load_config(args.config, offline=args.offline, mode=args.mode,
                             task=task_flag,
                             domain=args.domain)
        output_dir = config.ensure_output_dir()
        # Preserve task identity even when configuration validation rejects the job.
        result.update(domain=config.domain, task=config.task, requested_mode=config.mode,
                      effective_mode=config.effective_mode(), config=config.to_public_dict(),
                      provider=config.provider, model=config.model, modify=config.task == "modify",
                      case_model=config.case_model, parent_model=config.parent_model,
                      parent_result=config.parent_result)
        logger = Logger(log_file=output_dir / "agent.log")
        logger.status(f"OpenVSP AI {PRODUCT_VERSION} 设计后端 v{VERSION} 启动")
        logger.status(f"配置文件: {config.config_path}")
        task_desc = {
            "ga": "（遗传算法优化）",
            "modify": "（设计修改）",
            "forward": "（参数化正向设计）",
            "dynamics": "（高保真动稳定性与操纵性分析）",
        }.get(config.task, "（AI 设计）")
        logger.status(f"任务模式: {config.task.upper()}{task_desc}")
        logger.status(f"服务商: {config.provider_label} ({config.provider}) "
                      f"base_url={config.base_url or '<offline>'}")
        logger.status(f"模型: {config.model or '<offline>'} | "
                      f"运行模式: {config.effective_mode()} | "
                      f"API Key: {config.masked_key()}")
        logger.status(f"输出目录: {output_dir}")
        logger.status(f"报告模板: {config.template}")
        if config.case_model:
            logger.status(f"上传案例 .vsp3: {config.case_model}")
            if config.task == "ga" and config.seed_model:
                logger.status("GA 基线优先级: case_model > seed_model")
        if config.task == "ga":
            logger.status(f"GA 参数: {config.ga}")
            if config.seed_model:
                logger.status(f"GA 基线参考模型(seed_model): {config.seed_model}")
            logger.status(f"GA 工况覆盖: {config.operating_conditions or '<取自设计需求>'}")
        if config.attachments:
            logger.status(f"上传附件: {len(config.attachments)} 个文件")
            for attachment in config.attachments:
                logger.status(f"  附件: {attachment}")
        for warning in config.validate():
            logger.warn(warning)
        agent = DesignAgent(config, logger=logger)
        result = agent.run(persist_result=False)
        result["elapsed_s"] = round(time.time() - started, 1)
    except ConfigError as exc:
        message = f"配置错误: {exc}"
        if logger is not None:
            logger.error(message)
        else:
            print(f"[error] {message}", flush=True)
        result["error"] = message
    except VSPError as exc:
        message = f"OpenVSP/VSPAERO 错误: {exc}"
        if logger is not None:
            logger.error(message)
        else:
            print(f"[error] {message}", flush=True)
        result["error"] = message
    except KeyboardInterrupt:
        message = "用户中断"
        if logger is not None:
            logger.error(message)
        else:
            print(f"[error] {message}", flush=True)
        result["error"] = message
    except Exception as exc:  # pragma: no cover - 兜底
        message = f"未处理异常: {type(exc).__name__}: {exc}"
        if logger is not None:
            logger.error(message)
        else:
            print(f"[error] {message}", flush=True)
        result["error"] = message

    if agent is not None and "llm_calls" not in result:
        result.update(domain=agent.domain, llm_called=bool(agent.llm_calls),
                      llm_calls=agent.llm_calls)
    if logger is not None:
        result["log_tail"] = logger.tail(120)
        result["elapsed_s"] = result.get("elapsed_s", round(time.time() - started, 1))
    if output_dir is not None:
        try:
            target = write_result(output_dir, result)
            if logger is not None:
                logger.status(f"结果已写入: {target}")
        except OSError as exc:
            if logger is not None:
                logger.error(f"写入 result.json 失败: {exc}")
            result["ok"] = False
            result["error"] = result.get("error") or f"写入 result.json 失败: {exc}"
    else:
        if logger is None:
            # 配置都未能加载，无法写 result.json，只能返回非零
            pass

    if logger is not None:
        if result.get("ok"):
            logger.status(f"任务完成: report={result.get('report_path')} "
                          f"model={result.get('model_path')}")
        else:
            logger.error(f"任务失败: {result.get('error')}")
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
