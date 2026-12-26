"""Anthropic 兼容 Messages 翻译引擎（P4）。

协议：POST {base_url}/v1/messages
     x-api-key: <key>
     anthropic-version: 2023-06-01
     content-type: application/json
     body: {model, max_tokens: 1024, system, messages: [{role: "user", content}]}
响应：content[] 中 type=="text" 的 text 拼接。
无预设默认值、无环境变量回退，端点/模型/Key 三项必填。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .errors import TranslateError, from_http_status
from .openai_compat import DEFAULT_MT_PROMPT, _TIMEOUT_S, _UNSECURE_MSG
from ..netutil import (
    clean_header_value,
    is_secure_url,
    safe_urlopen,
    strip_url_suffixes,
)

ANTHROPIC_VERSION = "2023-06-01"
_SUFFIXES = ("/v1/messages", "/v1")


class AnthropicCompatTranslator:
    """translate(text, src, tgt, is_stale) -> str（Translator 协议实现）。"""

    def __init__(self, api_key: str, model: str,
                 base_url: str = "", prompt: str | None = None):
        self.api_key = api_key
        self.model = (model or "").strip()
        self.base_url = strip_url_suffixes(base_url, _SUFFIXES)
        self.prompt = prompt or DEFAULT_MT_PROMPT

    def _headers(self) -> dict[str, str]:
        return {
            "x-api-key": clean_header_value(self.api_key),
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    # ---------- Translator 协议 ----------
    def translate(self, text: str, source_lang: str, target_lang: str,
                  is_stale=None) -> str:
        if not text.strip():
            return ""
        if is_stale is not None and is_stale():
            return ""
        if not self.base_url or not self.model:
            raise TranslateError("permanent", "自定义翻译引擎未配置端点或模型，请在引擎卡片填写")
        if not (self.api_key or "").strip():
            raise TranslateError("permanent", "自定义翻译引擎未配置 Key")
        if not is_secure_url(self.base_url):
            raise TranslateError("permanent", _UNSECURE_MSG)
        try:
            sys_prompt = self.prompt.format(
                src=source_lang if source_lang != "auto" else "the detected language",
                tgt=target_lang)
        except (KeyError, ValueError, IndexError) as e:
            raise TranslateError("permanent", f"prompt 模板非法（{{{e}}}）：请检查配置档 prompt") from None
        body = json.dumps({
            "model": self.model,
            "max_tokens": 1024,
            "system": sys_prompt,
            "messages": [{"role": "user", "content": text}],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/v1/messages",
            data=body,
            headers=self._headers(),
            method="POST",
        )
        try:
            with safe_urlopen(req, timeout=_TIMEOUT_S) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body_txt = ""
            try:
                body_txt = e.read().decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                pass
            raise from_http_status(e.code, body_txt) from None
        except urllib.error.URLError as e:
            if "timed out" in str(e).lower():
                raise TranslateError("timeout", str(e)) from None
            raise TranslateError("network", str(e)) from None
        except TimeoutError:
            raise TranslateError("timeout", "request timeout") from None
        except (json.JSONDecodeError, ValueError):
            raise TranslateError("permanent", "响应不是合法 JSON（服务异常页？）") from None
        if not isinstance(data, dict):
            raise TranslateError("permanent", f"bad response: {str(data)[:200]}")
        content = data.get("content")
        if not isinstance(content, list):
            raise TranslateError("permanent", f"bad response: {str(data)[:200]}")
        texts = [
            block.get("text")
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        ]
        if not texts:
            raise TranslateError(
                "permanent", f"模型响应 content 无 text 块: {str(data)[:160]}")
        return "".join(texts).strip()

    def test_connection(self) -> tuple[bool, str]:
        """POST {base_url}/v1/messages (max_tokens=1) 探活。"""
        if not self.base_url:
            return False, "未配置翻译端点（base_url）"
        if not is_secure_url(self.base_url):
            return False, _UNSECURE_MSG
        if not self.model:
            return False, "未配置翻译模型名"
        if not (self.api_key or "").strip():
            return False, "未配置翻译引擎 Key（必填，无环境变量回退）"
        body = json.dumps({
            "model": self.model,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": "hi"}],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/v1/messages",
            data=body,
            headers=self._headers(),
            method="POST",
        )
        try:
            with safe_urlopen(req, timeout=8) as resp:
                d = json.loads(resp.read().decode("utf-8"))
                if not isinstance(d, dict) or not isinstance(d.get("content"), list):
                    return False, "响应不是合法 Anthropic Message JSON（端点/代理异常？）"
                return True, "Anthropic 连接正常"
        except urllib.error.HTTPError as e:
            return False, from_http_status(e.code).user_message()
        except (json.JSONDecodeError, ValueError):
            return False, "响应不是合法 JSON（端点地址是否写错？）"
        except Exception as e:  # noqa: BLE001
            return False, f"网络异常: {e}"
