"""Gemini 兼容批量 ASR（generateContent inline_data audio/wav，P4）。

复用 BatchAsrStream 的 VAD / 队列 / worker / 重试骨架（组合而非复制线程代码），
仅实现 transcribe(wav_bytes) -> str 与 test_connection() -> (bool, str)。
无预设默认值、无环境变量回退，端点/模型/Key 三项必填。
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request

from .http_batch import _TIMEOUT_S, _UNSECURE_MSG
from ..mt.errors import TranslateError, from_http_status
from ..mt.gemini_compat import (
    gemini_generate_url,
    normalize_gemini_base,
    parse_gemini_text,
    test_gemini_models,
)
from ..netutil import clean_header_value, is_secure_url, safe_urlopen

TRANSCRIBE_PROMPT = (
    "Transcribe the speech in this audio. "
    "Output only the transcript text, no commentary."
)
_MAX_INLINE_REQUEST_BYTES = 20 * 1024 * 1024  # Gemini inline_data 请求体 20MB 上限


class GeminiBatchAsr:
    """Gemini generateContent 语音转写客户端（无状态、线程安全只读）。"""

    def __init__(self, api_key: str, model: str,
                 base_url: str = "", language: str | None = None):
        self.api_key = api_key
        self.model = (model or "").strip()
        self.base_url = normalize_gemini_base(base_url)
        self.language = language

    def transcribe(self, wav_bytes: bytes) -> str:
        if not self.base_url or not self.model:
            raise TranslateError("permanent", "自定义识别引擎未配置端点或模型，请在引擎卡片填写")
        if not (self.api_key or "").strip():
            raise TranslateError("permanent", "自定义识别引擎未配置 Key")
        if not is_secure_url(self.base_url):
            raise TranslateError("permanent", _UNSECURE_MSG)
        body = json.dumps({
            "contents": [{
                "parts": [
                    {"text": TRANSCRIBE_PROMPT},
                    {"inline_data": {
                        "mime_type": "audio/wav",
                        "data": base64.b64encode(wav_bytes).decode("ascii"),
                    }},
                ]
            }]
        }).encode("utf-8")
        if len(body) > _MAX_INLINE_REQUEST_BYTES:
            raise TranslateError("permanent", "音频请求体超过 Gemini 20MB 上限")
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
            txt = ""
            try:
                txt = e.read().decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                pass
            raise from_http_status(e.code, txt) from None
        except urllib.error.URLError as e:
            if "timed out" in str(e).lower():
                raise TranslateError("timeout", str(e)) from None
            raise TranslateError("network", str(e)) from None
        except TimeoutError:
            raise TranslateError("timeout", "request timeout") from None
        except (json.JSONDecodeError, ValueError):
            raise TranslateError("permanent", "响应不是合法 JSON（服务异常页？）") from None
        return parse_gemini_text(data, allow_empty=True)

    def test_connection(self) -> tuple[bool, str]:
        return test_gemini_models(self.base_url, self.api_key, label="ASR")
