"""OpenAI 兼容 HTTP 客户端（仅使用 Python 标准库 urllib）。

- ``list_models``  GET  ``{base_url}/models``
- ``chat``         POST ``{base_url}/chat/completions``（支持 tools / tool_calls）

所有错误统一为 :class:`ProviderError`，错误信息中会抹除 API key，绝不打印明文 key。
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_TIMEOUT = 60.0
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
USER_AGENT = "OpenVSP-R2-AI-Design/1.0"


class ProviderError(RuntimeError):
    """LLM 服务调用失败（网络 / HTTP 状态 / 协议解析）。"""

    def __init__(self, message: str, *, status_code: int | None = None,
                 url: str = "", body: str = "", kind: str = "error"):
        super().__init__(message)
        self.status_code = status_code
        self.url = url
        self.body = body
        self.kind = kind

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "kind": self.kind,
            "status_code": self.status_code,
            "url": self.url,
            "error": str(self),
            "body": self.body[:2000],
        }


_BLOCKED_METADATA_HOSTS = frozenset({
    "169.254.169.254",
    "169.254.170.2",
    "169.254.169.253",
    "100.100.100.200",
    "metadata.google.internal",
    "metadata.goog",
    "fd00:ec2::254",
})

_BLOCKED_METADATA_IPS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


def _normalize_hostname(host: str) -> str:
    return (host or "").strip().strip("[]").rstrip(".").lower()


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = _normalize_hostname(host)
    if not cleaned:
        return None
    # 处理带 zone id 的 IPv6（如 fe80::1%eth0）
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        pass
    # 处理整数/十六进制/八进制/简写 IPv4（如 2852039166、0xa9fea9fe、0251.0376.0251.0376、169.254.43518）
    try:
        packed = socket.inet_aton(cleaned)
        return ipaddress.IPv4Address(packed)
    except OSError:
        pass
    try:
        val = int(cleaned, 0)
        if 0 <= val <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(val)
    except ValueError:
        pass
    return None


def _unwrap_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def _is_blocked_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip_obj = _unwrap_ip(ip_obj)
    if ip_obj.is_unspecified or ip_obj.is_multicast:
        return True
    for net in _BLOCKED_METADATA_IPS:
        if ip_obj.version == net.version and ip_obj in net:
            return True
    return False


def _is_local_or_private_host(host: str) -> bool:
    norm = _normalize_hostname(host)
    if not norm:
        return False
    if norm == "localhost" or norm.endswith(".localhost"):
        return True
    ip_obj = _parse_ip_literal(norm)
    if ip_obj is None:
        return False
    ip_obj = _unwrap_ip(ip_obj)
    if _is_blocked_ip(ip_obj):
        return False
    if ip_obj.is_loopback:
        return True
    if isinstance(ip_obj, ipaddress.IPv4Address):
        return any(
            ip_obj in ipaddress.ip_network(cidr)
            for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        )
    return bool(ip_obj.is_private)


def _validate_url_host(host: str, *, resolve_dns: bool = True) -> None:
    norm = _normalize_hostname(host)
    if not norm:
        raise ProviderError("base_url 缺少主机名", kind="config")
    if norm in _BLOCKED_METADATA_HOSTS:
        raise ProviderError(f"base_url 禁止指向云元数据地址: {norm}", kind="config")
    ip_obj = _parse_ip_literal(norm)
    if ip_obj is not None:
        if _is_blocked_ip(ip_obj):
            raise ProviderError(f"base_url 禁止指向受限/元数据地址: {norm}", kind="config")
        return
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(norm, None, type=socket.SOCK_STREAM)
        except OSError:
            return
        for info in infos:
            addr = info[4][0]
            resolved = _parse_ip_literal(addr)
            if resolved is not None and _is_blocked_ip(resolved):
                raise ProviderError(
                    f"目标主机 {norm} 解析至受限/元数据地址: {addr}", kind="config"
                )


def _effective_port(parsed: urllib.parse.ParseResult) -> int | None:
    try:
        if parsed.port is not None:
            return parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() == "https":
        return 443
    if parsed.scheme.lower() == "http":
        return 80
    return None


def _validate_insecure_http(parsed: urllib.parse.ParseResult, api_key: str) -> None:
    if parsed.scheme.lower() != "http":
        return
    if not (api_key or "").strip():
        return
    if os.environ.get("OPENVSP_AI_ALLOW_INSECURE_HTTP") == "1":
        return
    host = _normalize_hostname(parsed.hostname or "")
    if _is_local_or_private_host(host):
        return
    raise ProviderError(
        f"拒绝通过明文 http:// 向非本地/公网地址发送 API key: {host}（请改用 https:// 或显式设置 OPENVSP_AI_ALLOW_INSECURE_HTTP=1）",
        kind="config",
    )


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """跨源重定向时自动剥离 Authorization 头并拦截云元数据/SSRF 地址。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        old_parsed = urllib.parse.urlparse(req.full_url)
        new_parsed = urllib.parse.urlparse(resolved_url)
        scheme = (new_parsed.scheme or "").lower()
        host = _normalize_hostname(new_parsed.hostname or "")
        if scheme not in ("http", "https") or not host:
            raise urllib.error.URLError(f"拒绝重定向至不安全地址: {scheme}://{host}")
        if new_parsed.username or new_parsed.password:
            raise urllib.error.URLError("拒绝重定向至包含内嵌凭据的地址")
        try:
            _validate_url_host(host, resolve_dns=True)
        except ProviderError as exc:
            raise urllib.error.URLError(str(exc)) from exc
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved_url)
        if new_req is not None and (
            old_parsed.scheme.lower() != scheme
            or _normalize_hostname(old_parsed.hostname or "") != host
            or _effective_port(old_parsed) != _effective_port(new_parsed)
        ):
            for header_name in list(new_req.headers.keys()):
                if header_name.lower() == "authorization":
                    new_req.headers.pop(header_name, None)
            for header_name in list(new_req.unredirected_hdrs.keys()):
                if header_name.lower() == "authorization":
                    new_req.unredirected_hdrs.pop(header_name, None)
        return new_req


_SAFE_OPENER = urllib.request.build_opener(_SafeRedirectHandler())


def normalize_base_url(base_url: str) -> str:
    """把用户填写的 base_url 归一化成可拼接 ``/models`` 的前缀。"""
    value = (base_url or "").strip()
    if not value:
        raise ProviderError("base_url 为空", kind="config")
    # 处理 localhost:11434/v1、127.0.0.1:8000/v1、[::1]:11434/v1 等无协议头形式
    if "://" not in value:
        first_colon = value.find(":")
        first_slash = value.find("/")
        looks_like_ipv6 = value.startswith("[")
        looks_like_host_port = (
            first_colon != -1
            and value[first_colon + 1 : first_colon + 2].isdigit()
        )
        if looks_like_ipv6 or first_colon == -1 or (first_slash != -1 and first_slash < first_colon) or looks_like_host_port:
            host_part = value.split("/", 1)[0]
            if host_part.startswith("[") and "]" in host_part:
                host_only = host_part[1 : host_part.index("]")]
            elif ":" in host_part:
                host_only = host_part.split(":", 1)[0]
            else:
                host_only = host_part
            default_scheme = "http://" if _is_local_or_private_host(host_only) else "https://"
            value = default_scheme + value
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ProviderError(f"base_url 协议不支持: {parsed.scheme}", kind="config")
    if not parsed.netloc or not parsed.hostname:
        raise ProviderError("base_url 缺少主机名", kind="config")
    if parsed.username or parsed.password:
        raise ProviderError("base_url 禁止内嵌用户名/密码凭据", kind="config")
    _validate_url_host(parsed.hostname, resolve_dns=False)
    # 先去掉 query / fragment，再剥离完整 endpoint 后缀
    path = (parsed.path or "").rstrip("/")
    for suffix in ("/chat/completions", "/chat", "/models"):
        if path.endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
    return urllib.parse.urlunparse((parsed.scheme.lower(), parsed.netloc, path, "", "", "")).rstrip("/")


def _redact(text: str, api_key: str) -> str:
    if not text:
        return text
    key = (api_key or "").strip()
    if not key:
        return text
    for variant in (key, urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key)):
        if variant and variant in text:
            text = text.replace(variant, "***")
    return text


def _request_json(method: str, url: str, api_key: str,
                  payload: dict[str, Any] | None = None,
                  timeout: float = DEFAULT_TIMEOUT,
                  max_attempts: int = 3) -> dict[str, Any]:
    parsed_url = urllib.parse.urlparse(url)
    _validate_url_host(parsed_url.hostname or "", resolve_dns=True)
    _validate_insecure_http(parsed_url, api_key)
    data = None
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if (api_key or "").strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)

    # 429/5xx 为常见临时限流/服务波动（GLM 并发不足会返回 429），带退避重试。
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            with _SAFE_OPENER.open(request, timeout=timeout) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise ProviderError(
                        _redact(f"响应体超过上限 {MAX_RESPONSE_BYTES} 字节 (url={url})", api_key),
                        url=_redact(url, api_key), kind="protocol",
                    )
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                snippet = _redact(raw[:500].decode("utf-8", errors="replace"), api_key)
                raise ProviderError(
                    _redact(f"响应不是合法 JSON: {exc} (url={url})", api_key),
                    url=_redact(url, api_key), body=snippet, kind="protocol",
                ) from exc
        except urllib.error.HTTPError as exc:
            retryable = exc.code in (429, 500, 502, 503, 504)
            if retryable and attempt < attempts - 1:
                delay = 5.0 * (attempt + 1)
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                if retry_after:
                    try:
                        delay = max(1.0, float(retry_after))
                    except ValueError:
                        pass
                try:
                    exc.close()
                except Exception:
                    pass
                time.sleep(min(delay, 30.0))
                continue
            body = ""
            try:
                body = exc.read(65536).decode("utf-8", errors="replace")
            except Exception:  # pragma: no cover
                pass
            body = _redact(body, api_key)
            detail = _extract_error_message(body)
            raise ProviderError(
                _redact(f"HTTP {exc.code} {detail} (url={url})", api_key),
                status_code=exc.code, url=_redact(url, api_key), body=body, kind="http",
            ) from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                if attempt < attempts - 1:
                    time.sleep(3.0 * (attempt + 1))
                    continue
                raise ProviderError(
                    _redact(f"连接超时（{timeout:.0f}s） (url={url})", api_key),
                    url=_redact(url, api_key), kind="timeout",
                ) from exc
            raise ProviderError(
                _redact(f"网络连接失败: {reason} (url={url})", api_key),
                url=_redact(url, api_key), kind="network",
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            if attempt < attempts - 1:
                time.sleep(3.0 * (attempt + 1))
                continue
            safe_url = _redact(url, api_key)
            raise ProviderError(
                f"请求超时（{timeout:.0f}s） (url={safe_url})", url=safe_url, kind="timeout"
            ) from exc
        except OSError as exc:
            safe_url = _redact(url, api_key)
            raise ProviderError(
                _redact(f"网络错误: {exc} (url={safe_url})", api_key), url=safe_url, kind="network"
            ) from exc
    safe_url = _redact(url, api_key)
    raise ProviderError(
        f"HTTP 请求重试失败 (url={safe_url})", url=safe_url, kind="network")


def _extract_error_message(body: str) -> str:
    if not body:
        return ""
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body[:300]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error)[:300]
        if isinstance(error, str):
            return error[:300]
        for key in ("message", "msg", "detail"):
            if data.get(key):
                return str(data[key])[:300]
    return body[:300]


# --------------------------------------------------------------------------- #
# 公开 API
# --------------------------------------------------------------------------- #
def list_models(base_url: str, api_key: str, timeout: float = DEFAULT_TIMEOUT,
                max_attempts: int = 3) -> list[str]:
    """GET /models，返回模型 id 列表（保持服务端顺序，去重）。"""
    base = normalize_base_url(base_url)
    url = f"{base}/models"
    data = _request_json("GET", url, api_key, timeout=timeout, max_attempts=max_attempts)
    entries: Any = data.get("data") if isinstance(data, dict) else data
    models: list[str] = []
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, dict):
                model_id = item.get("id") or item.get("name") or item.get("model")
            else:
                model_id = item
            if isinstance(model_id, str) and model_id.strip():
                model_id = model_id.strip()
                if model_id not in models:
                    models.append(model_id)
    if not models:
        safe_url = _redact(url, api_key)
        raise ProviderError(
            _redact(f"/models 响应中未找到模型列表: {json.dumps(data, ensure_ascii=False)[:400]}", api_key),
            url=safe_url, kind="protocol",
        )
    return models


def chat(base_url: str, api_key: str, model: str,
         messages: list[dict[str, Any]],
         tools: list[dict[str, Any]] | None = None,
         temperature: float = 0.3,
         max_tokens: int | None = None,
         timeout: float = DEFAULT_TIMEOUT,
         tool_choice: str | dict[str, Any] | None = "auto",
         response_format: dict[str, Any] | None = None,
         max_attempts: int = 3) -> dict[str, Any]:
    """POST /chat/completions，返回归一化后的响应。

    返回 dict 结构::

        {
          "id": str, "model": str, "content": str,
          "tool_calls": [{"id": str, "name": str,
                          "arguments": dict | None, "arguments_raw": str}],
          "finish_reason": str, "usage": dict, "raw": dict
        }
    """
    if not isinstance(messages, list) or not messages:
        raise ProviderError("messages 不能为空", kind="config")
    if not model:
        raise ProviderError("model 不能为空", kind="config")
    base = normalize_base_url(base_url)
    # Kimi coding endpoint only accepts temperature=1.0 (HTTP 400 otherwise).
    if "api.kimi.com/coding" in base.lower():
        temperature = 1.0
    url = f"{base}/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
    if max_tokens:
        payload["max_tokens"] = int(max_tokens)
    if response_format:
        payload["response_format"] = response_format

    data = _request_json("POST", url, api_key, payload=payload, timeout=timeout,
                         max_attempts=max_attempts)
    return _normalize_chat_response(data, url, api_key)


def _normalize_chat_response(data: Any, url: str, api_key: str) -> dict[str, Any]:
    safe_url = _redact(url, api_key)
    if not isinstance(data, dict):
        raise ProviderError(f"chat 响应不是 JSON 对象 (url={safe_url})", url=safe_url,
                            body=_redact(str(data)[:500], api_key), kind="protocol")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ProviderError(
            _redact(f"chat 响应缺少 choices: {json.dumps(data, ensure_ascii=False)[:400]}",
                    api_key),
            url=safe_url, kind="protocol",
        )
    choice = choices[0] if isinstance(choices[0], dict) else {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list):  # 少数服务商返回分段 content
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    content = (content or "").strip() if isinstance(content, str) else ""

    tool_calls: list[dict[str, Any]] = []
    raw_calls = message.get("tool_calls") or []
    if isinstance(raw_calls, list):
        for index, call in enumerate(raw_calls):
            if not isinstance(call, dict):
                continue
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            name = str(function.get("name") or "").strip()
            arguments_raw = function.get("arguments")
            if isinstance(arguments_raw, dict):
                arguments = arguments_raw
                arguments_raw = json.dumps(arguments_raw, ensure_ascii=False)
                arguments_error = None
            else:
                arguments_raw = str(arguments_raw or "")
                arguments = None
                arguments_error = None
                if not arguments_raw.strip():
                    arguments = {}
                    arguments_raw = "{}"
                else:
                    try:
                        parsed = json.loads(arguments_raw)
                        if isinstance(parsed, dict):
                            arguments = parsed
                        else:
                            arguments_error = "tool arguments must be a JSON object"
                    except json.JSONDecodeError as exc:
                        arguments = None
                        arguments_error = f"invalid JSON: {exc}"
            call_id = str(call.get("id") or f"call_{index}")
            if name:
                tool_calls.append({
                    "id": call_id,
                    "name": name,
                    "arguments": arguments,
                    "arguments_raw": arguments_raw,
                    "arguments_error": arguments_error,
                })

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    reasoning_content = message.get("reasoning_content")
    out = {
        "id": str(data.get("id") or ""),
        "model": str(data.get("model") or ""),
        "content": content,
        "tool_calls": tool_calls,
        "finish_reason": str(choice.get("finish_reason") or ""),
        "usage": usage,
        "raw": data,
    }
    if reasoning_content is not None:
        out["reasoning_content"] = reasoning_content
    return out


def list_models_or_default(base_url: str, api_key: str,
                           fallback: list[str] | tuple[str, ...] = (),
                           timeout: float = DEFAULT_TIMEOUT) -> tuple[list[str], str]:
    """获取模型清单：先请求 ``/models``，失败时回退内置清单。

    智谱 GLM 的 ``/models`` 未官方文档化，可能 404/401；此时必须回退
    ``PROVIDER_PRESETS`` 的 ``builtin_models``，保证设置界面仍可选用模型。

    Returns
    -------
    (models, source) — source 为 ``"remote"`` 或 ``"builtin"``。
    """
    try:
        models = list_models(base_url, api_key, timeout=timeout)
        if models:
            return models, "remote"
    except ProviderError as exc:
        if not fallback:
            raise
        return [str(item) for item in fallback], f"builtin（/models 失败: {exc.kind}）"
    return [str(item) for item in fallback], "builtin"


def make_tool_message(tool_call_id: str, result: Any) -> dict[str, Any]:
    """把工具执行结果包装成 OpenAI tool 消息。"""
    if not isinstance(result, str):
        result = json.dumps(result, ensure_ascii=False, default=str)
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": result,
    }


def make_assistant_message(response: dict[str, Any]) -> dict[str, Any]:
    """把归一化响应还原成可回传给服务端的 assistant 消息（保留 reasoning_content 并防止脏 JSON）。"""
    message: dict[str, Any] = {"role": "assistant"}
    content = response.get("content") or ""
    tool_calls = response.get("tool_calls") or []
    message["content"] = content or None
    if response.get("reasoning_content") is not None:
        message["reasoning_content"] = response["reasoning_content"]
    if tool_calls:
        normalized_calls = []
        for idx, call in enumerate(tool_calls):
            args_dict = call.get("arguments")
            if isinstance(args_dict, dict):
                args_str = json.dumps(args_dict, ensure_ascii=False)
            elif isinstance(call.get("arguments_raw"), str) and call["arguments_raw"].strip():
                args_str = call["arguments_raw"]
            else:
                args_str = "{}"
            normalized_calls.append({
                "id": str(call.get("id") or f"call_{idx}"),
                "type": "function",
                "function": {
                    "name": call["name"],
                    "arguments": args_str,
                },
            })
        message["tool_calls"] = normalized_calls
    return message
