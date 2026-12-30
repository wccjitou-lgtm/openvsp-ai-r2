"""Validation shared by the natural-language design entry points."""

from __future__ import annotations

import ipaddress
import json
import math
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .providers import ProviderError, normalize_base_url


class StudioLLMError(ValueError):
    """The extraction failed before the studio started a solver."""


def is_loopback_url(base_url: str) -> bool:
    try:
        url = urlsplit(normalize_base_url(base_url))
        host = url.hostname or ""
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except (ProviderError, ValueError):
        return False


def _finite_number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("非有限数值")
    return value


def extract_json_object(content: str) -> dict[str, Any]:
    """Accept JSON and Markdown-wrapped JSON, but never NaN or infinities."""
    if not isinstance(content, str):
        raise StudioLLMError("模型输出不是文本")
    text = content.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].strip()
        if text[:4].lower() == "json":
            text = text[4:].strip()
    try:
        data = json.loads(text, parse_float=_finite_number, parse_constant=_finite_number)
    except (ValueError, RecursionError) as exc:
        raise StudioLLMError("模型未返回有效的 JSON 对象") from exc
    if not isinstance(data, dict):
        raise StudioLLMError("模型输出不是 JSON 对象")
    return data


def load_parent_result(filename: str) -> dict[str, Any]:
    """Infer the domain for older result files without a top-level domain."""
    path = Path(filename)
    try:
        if (str(path).startswith(("\\\\", "//")) or path.suffix.lower() != ".json"
                or not path.is_file() or path.stat().st_size > 64 * 1024 * 1024):
            raise ValueError
        parent = json.loads(path.read_text(encoding="utf-8-sig"),
                            parse_float=_finite_number, parse_constant=_finite_number)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("无法读取上一轮设计结果，请确认本地 result.json 有效") from exc
    if not isinstance(parent, dict) or parent.get("ok") is False:
        raise ValueError("上一轮设计未成功，不能作为修改基线")
    metrics = parent.get("metrics")
    if not isinstance(metrics, dict):
        raise ValueError("上一轮结果缺少设计参数")
    groups = {"propeller": "propeller", "airfoil": "airfoil", "aircraft": "design"}
    domain = parent.get("domain")
    if not domain or domain == "auto":
        domain = next((key for key, group in groups.items() if metrics.get(group)), None)
    if not isinstance(domain, str) or domain not in groups:
        raise ValueError("无法确定上一轮设计领域")
    baseline = metrics.get(groups[domain])
    if not isinstance(baseline, dict) or not baseline:
        raise ValueError("上一轮结果与设计领域不匹配或缺少基线")
    parent["domain"] = domain
    return parent
