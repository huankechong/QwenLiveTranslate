"""DeepL Voice 一体化引擎（P3b，Aure v2 会话符合条件时服务端自动启用）。

协议（DeepL Voice API，两步连接）：
  1. POST https://api.deepl.com/v3/voice/realtime
           Authorization: DeepL-Auth-Key KEY
           {source_media_content_type:"audio/pcm;encoding=s16le;rate=16000",
            source_language, source_language_mode:"fixed"|"auto",
            target_languages:[...]}
     → {streaming_url, token, session_id}（一次性）
  2. 连接  streaming_url?token=TOKEN（WebSocket）
  3. 循环  source_media_chunk {data:base64(16k PCM)}
  4. 收    source_transcript_update {concluded:[{text}], tentative:[{text}]}  原文
           target_transcript_update {language, concluded, tentative}         译文
           end_of_source_transcript / end_of_target_transcript              句终
           end_of_stream / error
  5. 结束  end_of_source_media {} → ws.close

Aure v2（grill 分支②）：固定源语言（非 auto）时会话满足加速条件，服务端
自动启用；auto 时用标准引擎。不强制、不弹窗（UI 提示「手选源语言可加速」）。

免费层 key 以 :fx 结尾 → api-free.deepl.com 域。
线程模型与 realtime_client 同构。回调签名冻结。
"""

from __future__ import annotations

import base64
import json
import os
import threading
import urllib.error
import urllib.request

import websocket

from .. import config
from .base import AudioSpec, EngineCaps, LiveEngine
from .netutil import clean_header_value, is_secure_url, is_secure_ws_url, safe_urlopen


class DeepLVoiceClient:
    """把 DeepL Voice 事件流翻译成统一回调（协议层，可单测）。"""

    def __init__(self, target_lang, on_source, on_translation, on_status,
                 on_error, source_lang="auto", api_key=None,
                 on_disconnect=None, session_url=None, **_kw):
        self.target_lang = target_lang
        self.source_lang = source_lang
        self.api_key_override = api_key
        self.on_source = on_source
        self.on_translation = on_translation
        self.on_status = on_status
        self.on_error = on_error
        self.on_disconnect = on_disconnect
        self._session_url_override = (session_url or "").strip()

        self.ws = None
        self.connected = threading.Event()
        self.session_ready = threading.Event()
        self._closed = threading.Event()
        self._connect_done = threading.Event()
        self._ws_failed = False
        self.source = "mic"
        self._src_concluded = ""
        self._trn_concluded = ""

    def _session_url(self, api_key: str) -> str:
        if self._session_url_override:
            return self._session_url_override
        # 免费层 key 以 :fx 结尾
        if api_key.rstrip().endswith(":fx"):
            return config.DEEPL_VOICE_SESSION_URL_FREE
        return config.DEEPL_VOICE_SESSION_URL

    def _request_session(self, api_key: str, timeout: float):
        """POST 拿一次性 streaming_url + token。返回 (ws_url, err_msg)。"""
        url = self._session_url(api_key)
        if not is_secure_url(url):
            return None, "DeepL session_url 必须是 https://（本机地址除外）"
        fixed = self.source_lang and self.source_lang != "auto"
        payload = {
            "source_media_content_type": "audio/pcm;encoding=s16le;rate=16000",
            "source_language": self.source_lang if fixed else None,
            "source_language_mode": "fixed" if fixed else "auto",
            "target_languages": [self.target_lang],
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"DeepL-Auth-Key {clean_header_value(api_key)}",
            })
        try:
            with safe_urlopen(req, timeout=timeout) as resp:
                d = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return None, f"DeepL 会话请求失败（HTTP {e.code}）：检查 key/语种"
        except (json.JSONDecodeError, ValueError):
            return None, "DeepL 响应不是合法 JSON"
        except Exception as e:  # noqa: BLE001
            return None, f"网络异常: {e}"
        if not isinstance(d, dict):
            return None, "DeepL 响应不是 JSON 对象"
        stream_url = d.get("streaming_url")
        token = d.get("token")
        if not stream_url or not token:
            return None, f"DeepL 未返回 streaming_url/token: {d.get('message', '')}"
        from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, quote
        parts = urlsplit(stream_url)
        q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k != "token"]
        q.append(("token", token))
        ws_url = urlunsplit((parts.scheme, parts.netloc, parts.path,
                             urlencode(q, quote_via=quote), parts.fragment))
        return ws_url, None

    # ---------- 发送 ----------
    def _send(self, obj: dict):
        if self.ws is None or not self.connected.is_set():
            return
        try:
            self.ws.send(json.dumps(obj, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            if not self._closed.is_set():
                self.on_error(f"发送失败: {e}")

    # ---------- 生命周期 ----------
    def connect(self, timeout: float = 15.0) -> bool:
        api_key = (self.api_key_override
                   or os.environ.get(config.DEEPL_API_KEY_ENV, "")).strip()
        if not api_key:
            self.on_error(f"未配置 key：请在控制台设置或设环境变量 {config.DEEPL_API_KEY_ENV}")
            return False
        ws_url, err = self._request_session(api_key, timeout)
        if err:
            self.on_error(err)
            return False
        if not is_secure_ws_url(ws_url):
            self.on_error("DeepL streaming_url 必须是 wss://（本机地址除外）")
            return False
        self.ws = websocket.WebSocketApp(
            ws_url,
            on_open=self._on_open,
            on_message=self._on_message,
            on_error=self._on_ws_error,
            on_close=self._on_ws_close,
        )
        self._connect_done.clear()
        self._ws_failed = False
        threading.Thread(target=self.ws.run_forever, daemon=True,
                         kwargs={"ping_interval": 20, "ping_timeout": 10}).start()
        self._connect_done.wait(timeout)
        if self.session_ready.is_set():
            return True
        self._abort()
        if self._closed.is_set() and not self._ws_failed:
            return False
        if not self._ws_failed:
            self.on_error("连接/会话建立超时，检查网络与 key")
        return False

    def _abort(self):
        self._closed.set()
        self._connect_done.set()
        try:
            if self.ws is not None:
                self.ws.close()
        except Exception:  # noqa: BLE001
            pass

    def close(self):
        self._closed.set()
        self._connect_done.set()
        ws = self.ws
        if ws is None:
            return
        try:
            if self.connected.is_set():
                self._send({"end_of_source_media": {}})
            ws.close()
        except Exception:  # noqa: BLE001
            pass

    # ---------- 回调（ws 线程） ----------
    def _on_open(self, _ws):
        if self._closed.is_set():
            self._connect_done.set()
            try:
                _ws.close()
            except Exception:  # noqa: BLE001
                pass
            return
        self.connected.set()
        # DeepL WS 连上即可推流（无 setup 握手）
        self.session_ready.set()
        self._connect_done.set()
        self.on_status(f"就绪 · {self.source_label()} → {self.target_lang.upper()} · 开始说话")

    def _on_ws_error(self, _ws, err):
        self._ws_failed = True
        self._connect_done.set()
        if self._closed.is_set():
            return
        self.on_error(f"DeepL WebSocket 错误: {err}")

    def _on_ws_close(self, _ws, code, msg):
        self.session_ready.clear()
        self.connected.clear()
        if not self._closed.is_set():
            self._ws_failed = True
        self._connect_done.set()
        if not self._closed.is_set():
            if self.on_disconnect is not None:
                try:
                    self.on_disconnect(code, msg)
                except Exception:  # noqa: BLE001
                    pass
            else:
                self.on_status(f"连接断开 (code={code} {msg})")

    # ---------- 事件路由 ----------
    def _on_message(self, _ws, message):
        if isinstance(message, (bytes, bytearray)):
            try:
                message = message.decode("utf-8")
            except Exception:  # noqa: BLE001
                return
        try:
            data = json.loads(message)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(data, dict) or self._closed.is_set():
            return
        if "source_transcript_update" in data:
            self._src_concluded = self._apply_update(
                data["source_transcript_update"], self._src_concluded,
                self.on_source, is_source=True)
        elif "target_transcript_update" in data:
            upd = data["target_transcript_update"]
            # 只处理目标语种（请求里只配了一个）
            if isinstance(upd, dict) and upd.get("language", self.target_lang) == self.target_lang:
                self._trn_concluded = self._apply_update(
                    upd, self._trn_concluded, self.on_translation, is_source=False)
        elif "end_of_source_transcript" in data:
            if self._src_concluded:
                self.on_source(None, self._src_concluded, True)
            self._src_concluded = ""
        elif "end_of_target_transcript" in data:
            if self._trn_concluded:
                self.on_translation(self._trn_concluded, True)
            self._trn_concluded = ""
        elif "error" in data:
            e = data["error"]
            msg = e.get("message") if isinstance(e, dict) else str(e)
            self.on_error(f"DeepL 错误: {msg}")
        # end_of_stream：服务端收尾，无需特殊处理（close 由客户端发起）

    @staticmethod
    def _apply_update(upd, concluded: str, cb, is_source: bool):
        """concluded 累加 + tentative 预览 → 流式回调；返回新的 concluded 基。

        is_source=True 走 on_source(speaker,text,final)；否则 on_translation(text,final)。
        """
        if not isinstance(upd, dict):
            return concluded
        con = "".join(c.get("text", "") for c in upd.get("concluded", [])
                      if isinstance(c, dict))
        ten = "".join(c.get("text", "") for c in upd.get("tentative", [])
                      if isinstance(c, dict))
        new_concluded = concluded + con
        preview = new_concluded + ten
        if preview:
            try:
                if is_source:
                    cb(None, preview, False)
                else:
                    cb(preview, False)
            except Exception:  # noqa: BLE001
                pass
        return new_concluded

    # ---------- 推流 ----------
    def push_audio(self, pcm: bytes) -> None:
        self._send({"source_media_chunk": {
            "data": base64.b64encode(pcm).decode("ascii"),
        }})

    def source_label(self) -> str:
        return {"mic": "麦克风", "loopback": "系统声音"}.get(self.source, self.source)


class DeepLVoiceEngine(LiveEngine):
    """DeepL Voice（Aure v2）的 LiveEngine 包装（薄适配层）。"""

    provider_id = "deepl_voice"
    display_name = "DeepL Voice 同传（Aure v2）"
    caps = EngineCaps(streaming_asr=True, streaming_translation=True,
                      transport="hybrid")
    audio_spec = AudioSpec(sample_rate=16000)

    def __init__(self, target_lang, on_source, on_translation, on_status,
                 on_error, source_lang="auto", api_key=None,
                 on_disconnect=None, session_url=None, **_kw):
        self.on_error = on_error
        self._cfg_api_key = api_key or ""
        self._client = DeepLVoiceClient(
            target_lang, on_source, on_translation, on_status, on_error,
            source_lang=source_lang, api_key=api_key,
            on_disconnect=on_disconnect, session_url=session_url,
        )

    def test_connection(self) -> tuple[bool, str]:
        """DeepL 用量端点探活（/v2/usage，免费/付费域自适应）。"""
        key = (self._cfg_api_key
               or os.environ.get(config.DEEPL_API_KEY_ENV, "")).strip()
        if not key:
            return False, "未配置 key"
        base = ("https://api-free.deepl.com" if key.endswith(":fx")
                else "https://api.deepl.com")
        req = urllib.request.Request(
            f"{base}/v2/usage",
            headers={"Authorization": f"DeepL-Auth-Key {clean_header_value(key)}"})
        try:
            with safe_urlopen(req, timeout=8) as resp:
                d = json.loads(resp.read().decode("utf-8"))
                if not isinstance(d, dict):
                    return False, "响应不是合法 JSON 对象（端点/代理异常？）"
                return True, "DeepL 连接正常（key 有效）"
        except urllib.error.HTTPError as e:
            return False, f"key 无效或未授权（HTTP {e.code}）"
        except (json.JSONDecodeError, ValueError):
            return False, "响应不是合法 JSON（端点/代理异常？）"
        except Exception as e:  # noqa: BLE001
            return False, f"网络异常: {e}"

    @property
    def connected(self):
        return self._client.connected

    @property
    def session_ready(self):
        return self._client.session_ready

    @property
    def source(self):
        return self._client.source

    @source.setter
    def source(self, v):
        self._client.source = v

    def connect(self, timeout: float = 15.0) -> bool:
        return self._client.connect(timeout=timeout)

    def push_audio(self, pcm: bytes) -> None:
        self._client.push_audio(pcm)

    def close(self) -> None:
        self._client.close()
