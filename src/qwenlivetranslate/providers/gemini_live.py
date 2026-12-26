"""Gemini 4 Live Translate 一体化引擎（P3a）。

协议（Gemini Live API v1beta，AI Studio API key 路径）：
  1. 连接  wss://generativelanguage.googleapis.com/ws/...BidiGenerateContent?key=KEY
  2. 发    setup {model:"models/gemini-4-live-translate",
                  generationConfig:{responseModalities:["AUDIO"],
                                    translationConfig:{targetLanguageCode, echoTargetLanguage}},
                  inputAudioTranscription:{}, outputAudioTranscription:{}}
  3. 收    setupComplete → session_ready
  4. 循环  realtimeInput.audio {data:base64(16k/16bit/mono PCM), mimeType:"audio/pcm;rate=16000"}
  5. 收    serverContent.inputTranscription.text   原文（增量）
           serverContent.outputTranscription.text  译文（增量）
           serverContent.turnComplete / generationComplete  句终
           goAway {timeLeft}                       服务端将断开 → on_disconnect 重连
  6. 结束  realtimeInput.audioStreamEnd → ws.close

纯字幕（grill 分支①子决策 A）：responseModalities 仍 AUDIO（模型要求），
只取 input/output 转写做字幕，不播放 24k 译音。

线程模型与 realtime_client.LiveTranslateClient 同构：WebSocketApp 独立
线程 run_forever；推流循环按 session_ready 节拍 push_audio。回调签名冻结：
on_source(speaker,text,final) / on_translation(text,final) / on_status /
on_error / on_disconnect(code,msg)。
"""

from __future__ import annotations

import base64
import json
import os
import threading

import websocket  # websocket-client（与 qwen 同依赖）

from .. import config
from .base import AudioSpec, EngineCaps, LiveEngine


class GeminiLiveClient:
    """把 Gemini Live 事件流翻译成统一回调（协议层，可单测）。"""

    def __init__(self, target_lang, on_source, on_translation, on_status,
                 on_error, source_lang="auto", api_key=None,
                 on_disconnect=None, model=None, ws_url=None):
        self.target_lang = target_lang
        self.source_lang = source_lang
        self.api_key_override = api_key
        self.model = (model or "").strip() or config.GEMINI_LIVE_MODEL
        self._base_ws = (ws_url or "").strip() or config.GEMINI_LIVE_WS
        self.on_source = on_source
        self.on_translation = on_translation
        self.on_status = on_status
        self.on_error = on_error
        self.on_disconnect = on_disconnect

        self.ws = None
        self.connected = threading.Event()
        self.session_ready = threading.Event()
        self._closed = threading.Event()
        self._connect_done = threading.Event()
        self._ws_failed = False
        self.source = "mic"
        # 当前句聚合（Gemini 转写是增量片段，无显式 item id）
        self._src_parts: list[str] = []
        self._trn_parts: list[str] = []

    # ---------- 发送 ----------
    def _send(self, obj: dict):
        if self.ws is None or not self.connected.is_set():
            return
        try:
            self.ws.send(json.dumps(obj, ensure_ascii=False))
        except Exception as e:  # noqa: BLE001
            if not self._closed.is_set():
                self.on_error(f"发送失败: {e}")

    def _compose_ws_url(self, api_key: str) -> str:
        from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, quote
        parts = urlsplit(self._base_ws)
        q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k != "key"]
        q.append(("key", api_key))
        return urlunsplit((parts.scheme, parts.netloc, parts.path,
                           urlencode(q, quote_via=quote), parts.fragment))

    # ---------- 生命周期 ----------
    def connect(self, timeout: float = 15.0) -> bool:
        from .netutil import is_secure_ws_url
        api_key = (self.api_key_override
                   or os.environ.get(config.GEMINI_API_KEY_ENV, "")).strip()
        if not api_key:
            self.on_error(f"未配置 key：请在控制台设置或设环境变量 {config.GEMINI_API_KEY_ENV}")
            return False
        url = self._compose_ws_url(api_key)
        if not is_secure_ws_url(url):
            self.on_error("Gemini ws_url 必须是 wss://（本机地址除外）")
            return False
        self.ws = websocket.WebSocketApp(
            url,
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
                self._send({"realtimeInput": {"audioStreamEnd": True}})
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
        self.on_status("已连接，配置会话…")
        setup = {
            "setup": {
                "model": f"models/{self.model}",
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "translationConfig": {
                        "targetLanguageCode": self.target_lang,
                        "echoTargetLanguage": False,
                    },
                },
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
            }
        }
        self._send(setup)

    def _on_ws_error(self, _ws, err):
        self._ws_failed = True
        self._connect_done.set()
        if self._closed.is_set():
            return
        self.on_error(f"Gemini WebSocket 错误: {err}")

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
        # Gemini WS 可能发二进制帧（protobuf JSON 封装）——统一解码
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
        if "setupComplete" in data:
            self.session_ready.set()
            self._connect_done.set()
            self.on_status(f"就绪 · {self.source_label()} → {self.target_lang.upper()} · 开始说话")
            return
        if "goAway" in data:
            # 服务端将在 timeLeft 后断开：主动通知 controller 重连
            if self.on_disconnect is not None and not self._closed.is_set():
                try:
                    self.on_disconnect(1000, "Gemini goAway（会话即将到期）")
                except Exception:  # noqa: BLE001
                    pass
            return
        sc = data.get("serverContent")
        if isinstance(sc, dict):
            self._handle_server_content(sc)
        err = data.get("error")
        if isinstance(err, dict):
            self.on_error(f"[{err.get('code', '')}] {err.get('message', '未知错误')}")

    def _handle_server_content(self, sc: dict):
        it = sc.get("inputTranscription")
        if isinstance(it, dict):
            txt = it.get("text")
            if isinstance(txt, str) and txt:
                self._src_parts.append(txt)
                self.on_source(None, "".join(self._src_parts), False)
        ot = sc.get("outputTranscription")
        if isinstance(ot, dict):
            txt = ot.get("text")
            if isinstance(txt, str) and txt:
                self._trn_parts.append(txt)
                self.on_translation("".join(self._trn_parts), False)
        # 句终：turnComplete / generationComplete → 落定当前句并复位
        if sc.get("turnComplete") or sc.get("generationComplete"):
            if self._src_parts:
                self.on_source(None, "".join(self._src_parts), True)
                self._src_parts = []
            if self._trn_parts:
                self.on_translation("".join(self._trn_parts), True)
                self._trn_parts = []

    # ---------- 推流 ----------
    def push_audio(self, pcm: bytes) -> None:
        self._send({"realtimeInput": {"audio": {
            "data": base64.b64encode(pcm).decode("ascii"),
            "mimeType": "audio/pcm;rate=16000",
        }}})

    def source_label(self) -> str:
        return {"mic": "麦克风", "loopback": "系统声音"}.get(self.source, self.source)


class GeminiLiveEngine(LiveEngine):
    """Gemini 4 Live Translate 的 LiveEngine 包装（薄适配层）。"""

    provider_id = "gemini_live_translate"
    display_name = "Gemini 4 Live 同传（一体化）"
    caps = EngineCaps(streaming_asr=True, streaming_translation=True,
                      transport="websocket")
    audio_spec = AudioSpec(sample_rate=16000)

    def __init__(self, target_lang, on_source, on_translation, on_status,
                 on_error, source_lang="auto", api_key=None,
                 on_disconnect=None, model=None, ws_url=None, **_kw):
        self.on_error = on_error
        self._cfg_api_key = api_key or ""
        self._client = GeminiLiveClient(
            target_lang, on_source, on_translation, on_status, on_error,
            source_lang=source_lang, api_key=api_key,
            on_disconnect=on_disconnect, model=model, ws_url=ws_url,
        )

    def test_connection(self) -> tuple[bool, str]:
        import urllib.error
        import urllib.request
        from .netutil import clean_header_value, safe_urlopen
        key = (self._cfg_api_key
               or os.environ.get(config.GEMINI_API_KEY_ENV, "")).strip()
        if not key:
            return False, "未配置 key"
        url = f"{config.GEMINI_MODELS_URL}?key={clean_header_value(key)}"
        req = urllib.request.Request(url)
        try:
            with safe_urlopen(req, timeout=8) as resp:
                d = json.loads(resp.read().decode("utf-8"))
                if not isinstance(d, dict):
                    return False, "响应不是合法 JSON 对象（端点/代理异常？）"
                models = d.get("models")
                n = len(models) if isinstance(models, list) else 0
                return True, f"Gemini 连接正常（{n} 个模型可用）"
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
