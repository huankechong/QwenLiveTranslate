"""Gemini 兼容 generateContent 翻译引擎 + 公共协议辅助（P4）。

协议：POST {base_url}/v1beta/models/{model}:generateContent
     x-goog-api-key: <key>
     Content-Type: application/json
     body: {contents: [{parts: [{text: ...}]}]}
响应：candidates[0].content.parts[].text 拼接。
探活：GET {base_url}/v1beta/models?key=<key>
无预设默认值、无环境变量回退，端点/模型/Key 三项必填。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from .errors import TranslateError, from_http_status
from .openai_compat import DEFAULT_MT_PROMPT, _TIMEOUT_S, _UNSECURE_MSG
from ..netutil import (
    clean_header_value,
    is_secure_url,
    safe_urlopen,
    strip_url_suffixes,
)

_GEMINI_SUFFIXES = ("/v1beta/models", "/v1beta")


def normalize_gemini_base(base_url: str) -> str:
    return strip_url_suffixes(base_url, _GEMINI_SUFFIXES)


def gemini_generate_url(base_url: str, model: str) -> str:
    norm = normalize_gemini_base(base_url)
    m = (model or "").strip()
    if m.startswith("models/"):
        m = m[len("models/"):]
    return f"{norm}/v1beta/models/{urllib.parse.quote(m, safe='')}:generateContent"


def parse_gemini_text(data, allow_empty: bool = False) -> str:
    if not isinstance(data, dict):
        raise TranslateError("permanent", f"bad response: {str(data)[:200]}")
    try:
        candidates = data["candidates"]
        if not isinstance(candidates, list) or not candidates:
            if allow_empty and isinstance(candidates, list):
                return ""
            raise KeyError("candidates")
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        if allow_empty and isinstance(content, dict) and "parts" not in content:
            return ""
        parts = content["parts"]
        if not isinstance(parts, list):
            raise TypeError("parts")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise TranslateError("permanent", f"bad response: {str(data)[:200]}") from None
    texts = [
        p.get("text")
        for p in parts
        if isinstance(p, dict) and isinstance(p.get("text"), str)
    ]
    if not texts:
        if allow_empty:
            return ""
        raise TranslateError(
            "permanent", f"模型响应 parts 无 text: {str(data)[:160]}")
    return "".join(texts).strip()


def test_gemini_models(base_url: str, api_key: str,
                       label: str = "翻译") -> tuple[bool, str]:
    """GET {base_url}/v1beta/models?key=<key> 探活（Gemini MT/ASR 共用）。"""
    norm = normalize_gemini_base(base_url)
    if not norm:
        return False, f"未配置{label}端点（base_url）"
    if not is_secure_url(norm):
        return False, _UNSECURE_MSG
    if not (api_key or "").strip():
        return False, f"未配置{label}引擎 Key（必填，无环境变量回退）"
    qkey = urllib.parse.quote(clean_header_value(api_key), safe="")
    req = urllib.request.Request(f"{norm}/v1beta/models?key={qkey}")
    try:
        with safe_urlopen(req, timeout=8) as resp:
            d = json.loads(resp.read().decode("utf-8"))
            if not isinstance(d, dict):
                return False, "响应不是 JSON 对象（端点/代理异常？）"
            models = d.get("models")
            n = len(models) if isinstance(models, list) else 0
            return True, f"Gemini 连接正常（{n} 个模型可用）"
    except urllib.error.HTTPError as e:
        return False, from_http_status(e.code).user_message()
    except (json.JSONDecodeError, ValueError):
        return False, "响应不是合法 JSON（端点地址是否写错？）"
    except Exception as e:  # noqa: BLE001
        return False, f"网络异常: {e}"


class GeminiCompatTranslator:
    """translate(text, src, tgt, is_stale) -> str（Translator 协议实现）。"""

    def __init__(self, api_key: str, model: str,
                 base_url: str = "", prompt: str | None = None):
        self.api_key = api_key
        self.model = (model or "").strip()
        self.base_url = normalize_gemini_base(base_url)
        self.prompt = prompt or DEFAULT_MT_PROMPT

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
            "contents": [{
                "parts": [{"text": f"{sys_prompt}\n\n{text}"}],
            }],
        }).encode("utf-8")
        req = urllib.request.Request(
            gemini_generate_url(self.base_url, self.model),
            data=body,
            headers={
                "x-goog-api-key": clean_header_value(self.api_key),
                "Content-Type": "application/json",
            },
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
        return parse_gemini_text(data, allow_empty=False)

    def test_connection(self) -> tuple[bool, str]:
        """GET {base_url}/v1beta/models?key=<key> 探活。"""
        return test_gemini_models(self.base_url, self.api_key, label="翻译")
