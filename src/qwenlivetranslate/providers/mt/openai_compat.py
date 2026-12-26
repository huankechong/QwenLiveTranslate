"""OpenAI 兼容 Chat 翻译引擎（自定义端点：OpenAI / DeepSeek / 硅基流动 / GLM / Ollama / vLLM…）。

协议：POST {base_url}/chat/completions
     Authorization: Bearer <key>；body: model/messages/temperature
用 urllib（标准库）而非引入 httpx——依赖最小化，worker 单线程调用
天然无并发竞争。P4：无预设默认值、无环境变量回退，端点/模型/Key 三项必填。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .errors import TranslateError, from_http_status
from ..netutil import clean_header_value, is_secure_url, safe_urlopen

_TIMEOUT_S = 15.0
_UNSECURE_MSG = "base_url 必须是 https://（拒绝明文发送 API key；本机地址除外）"
DEFAULT_MT_PROMPT = (
    "You are a real-time simultaneous interpreter. Translate the "
    "user's text from {src} to {tgt}. Output ONLY the translation, "
    "no explanations, no quotes, keep it concise and natural for "
    "live subtitles.")


class OpenAICompatTranslator:
    """translate(text, src, tgt, is_stale) -> str（Translator 协议实现）。"""

    def __init__(self, api_key: str, model: str,
                 base_url: str = "",
                 prompt: str | None = None, temperature: float = 0.3):
        self.api_key = api_key
        self.model = (model or "").strip()
        self.base_url = (base_url or "").strip().rstrip("/")
        self.temperature = temperature
        self.prompt = prompt or DEFAULT_MT_PROMPT

    # ---------- Translator 协议 ----------
    def translate(self, text: str, source_lang: str, target_lang: str,
                  is_stale=None) -> str:
        if not text.strip():
            return ""
        # R21 低-5：已过期/已停止的句子不再发外网请求（is_stale 此前未用）
        if is_stale is not None and is_stale():
            return ""
        # P3：自定义引擎未填全（端点/模型/key）→ 永久错误，明确提示
        if not self.base_url or not self.model:
            raise TranslateError("permanent", "自定义翻译引擎未配置端点或模型，请在引擎卡片填写")
        if not (self.api_key or "").strip():
            raise TranslateError("permanent", "自定义翻译引擎未配置 Key")
        # 安全：自定义端点误配 http:// 会把 key 明文发上公网（G-审计）
        if not is_secure_url(self.base_url):
            raise TranslateError("permanent", _UNSECURE_MSG)
        try:
            sys_prompt = self.prompt.format(
                src=source_lang if source_lang != "auto" else "the detected language",
                tgt=target_lang)
        except (KeyError, ValueError, IndexError) as e:
            # R20-L6：自定义 prompt 误写 {foo}/单个 { ——配置错误是永久性的，
            # 旧版冒泡到 worker 被当网络错对每句重试 4 次
            raise TranslateError("permanent", f"prompt 模板非法（{{{e}}}）：请检查配置档 prompt") from None
        body = json.dumps({
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": 512,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": text},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=body,
            headers={
                "Authorization": f"Bearer {clean_header_value(self.api_key)}",
                "Content-Type": "application/json",
            }, method="POST")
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
            # R12-H2：服务端返回非 JSON（HTML 错误页/空体）——permanent 而非 network
            raise TranslateError("permanent", "响应不是合法 JSON（服务异常页？）") from None
        # 解析
        try:
            msg = data["choices"][0]["message"]
            out = msg.get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise TranslateError("permanent", f"bad response: {str(data)[:200]}") from None
        # G-审计 M4：推理/限流模型的 content 可能是 null（内容在
        # reasoning_content 或空白）——旧实现 `"</think>" in out` 抛
        # TypeError，被 worker 当网络类异常重试 3 次后报"网络异常"。
        # content 为空是服务端语义问题，重试无意义 → permanent。
        if not isinstance(out, str):
            raise TranslateError(
                "permanent", f"模型响应 content 为空（{type(out).__name__}）: {str(data)[:160]}")
        # 剥 <think> 段（推理模型兜底）与首尾空白
        if "</think>" in out:
            out = out.rsplit("</think>", 1)[-1]
        return out.strip()

    def test_connection(self) -> tuple[bool, str]:
        """GET {base_url}/models 验 key 与网络（UI「测试连接」用）。"""
        if not self.base_url:
            return False, "未配置翻译端点（base_url）"
        if not is_secure_url(self.base_url):
            return False, _UNSECURE_MSG
        if not (self.api_key or "").strip():
            return False, "未配置翻译引擎 Key（必填，无环境变量回退）"
        req = urllib.request.Request(
            f"{self.base_url}/models",
            headers={"Authorization": f"Bearer {clean_header_value(self.api_key)}"})
        try:
            with safe_urlopen(req, timeout=8) as resp:
                d = json.loads(resp.read().decode("utf-8"))
                # R20-M9：非 dict JSON（[]/null/123）不得假绿；data 非 list
                # 不得 len() 抛 TypeError 误报网络异常
                if not isinstance(d, dict):
                    return False, "响应不是 JSON 对象（端点/代理异常？）"
                n = len(d["data"]) if isinstance(d.get("data"), list) else 0
                return True, f"连接正常（{n} 个模型可用）"
        except urllib.error.HTTPError as e:
            return False, from_http_status(e.code).user_message()
        except (json.JSONDecodeError, ValueError):
            return False, "响应不是合法 JSON（端点地址是否写错？）"
        except Exception as e:  # noqa: BLE001
            return False, f"网络异常: {e}"
