"""Minimal transport for an OpenAI-compatible Chat Completions service."""

import json
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx


class LLMError(RuntimeError):
    """A model-service or response error suitable for a local client."""


@dataclass(frozen=True)
class LLMConfig:
    endpoint: str
    model: str
    api_key: str = field(repr=False)
    timeout: float = 45.0

    @classmethod
    def from_env(cls):
        base = os.environ.get("HS_LLM_BASE_URL", "").strip().rstrip("/")
        model = os.environ.get("HS_LLM_MODEL", "").strip()
        if not base and not model:
            return None
        if not base or not model:
            raise ValueError("请同时设置 HS_LLM_BASE_URL 和 HS_LLM_MODEL。")
        try:
            address = urlsplit(base)
            valid = (address.scheme in {"http", "https"} and address.hostname
                     and not address.username and not address.password
                     and not address.query and not address.fragment)
            if not valid:
                raise ValueError
        except ValueError:
            raise ValueError("HS_LLM_BASE_URL 必须是 HTTP(S) 服务地址，密钥单独配置。") from None
        try:
            timeout = float(os.environ.get("HS_LLM_TIMEOUT_SECONDS", "45"))
            if not 1 <= timeout <= 300:
                raise ValueError
        except ValueError:
            raise ValueError("HS_LLM_TIMEOUT_SECONDS 须在 1 到 300 秒之间。") from None
        endpoint = base if base.endswith("/chat/completions") else base + "/chat/completions"
        key = os.environ.get("HS_LLM_API_KEY", "").strip()
        return cls(endpoint, model, key, timeout)


def _read_object(content):
    if isinstance(content, list):
        content = "".join(
            part["text"] for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    if not isinstance(content, str) or not content or len(content) > 64000:
        raise LLMError("模型未返回可用的文本结果。")
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL | re.IGNORECASE)
    content = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", content,
                          flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        content = fenced[1]
    try:
        result = json.loads(content)
    except (ValueError, RecursionError):
        raise LLMError("模型返回的结果不是有效的 JSON 对象。") from None
    if not isinstance(result, dict):
        raise LLMError("模型返回的结果不是有效的 JSON 对象。")
    return result


def request_object(client, config, instructions, data):
    headers = {"Authorization": f"Bearer {config.api_key}"} if config.api_key else {}
    body = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
        "max_tokens": 1400,
        "stream": False,
    }
    try:
        response = client.post(config.endpoint, headers=headers, json=body,
                               timeout=httpx.Timeout(config.timeout, connect=min(10, config.timeout)))
        response.raise_for_status()
    except httpx.TimeoutException:
        raise LLMError("模型服务响应超时，请稍后重试或检查模型配置。") from None
    except httpx.HTTPStatusError as exc:
        raise LLMError(f"模型服务返回 HTTP {exc.response.status_code}，请检查模型名和访问权限。") from None
    except (httpx.RequestError, ValueError):
        raise LLMError("无法连接模型服务，请检查服务地址和网络。") from None

    try:
        message = response.json()["choices"][0]["message"]
        content = message["content"]
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        raise LLMError("模型服务的响应格式无法识别。") from None
    return _read_object(content)
