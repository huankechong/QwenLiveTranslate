"""OpenAI 兼容批量 ASR（/audio/transcriptions）+ VAD 适配成 AsrStream。

链路：AudioCapture 帧喂 VadSegmenter → 成句 pcm → 入队 → 识别 worker
线程（WAV 编码 → POST multipart → 终稿文本）→ on_source(None, text, True)。
错误经 on_error 上报丢句（不拆会话——ASR 挂了字幕会停，翻译还能靠
worker 继续处理已识别句；连续失败由 pipeline 层上报状态）。

线程模型（G-审计 H3 / M2 整改）：
- push_audio（推流线程）只做 VAD 切句 + 入队（maxsize=3，满则丢最旧）：
  识别是秒级 HTTP，放在推流线程里会让尾延迟期静默丢音频帧；
- 独立 worker 线程串行识别，可重试错误（network/timeout/429/5xx）按
  retry_backoffs 退避，其余（401/402/永久错误）立即放弃本句；
- close()：先 vad.flush() 把未成句尾巴入队 → 置 _closing 让重试短路 →
  哨兵 None 排到队尾 → join 限时；超时后置 _closed 屏蔽迟到回调。
"""

from __future__ import annotations

import io
import json
import queue
import threading
import urllib.error
import urllib.request
import uuid
import wave

from ..base import AudioSpec
from ..mt.errors import TranslateError, from_http_status
from ..netutil import clean_header_value, clean_multipart_value, is_secure_url, safe_urlopen
from ..vad import VadSegmenter

# R21-M3：句丢弃标记（ASR 失败/空识别/队列丢段）——console 收到即
# 丢弃队头断句计时，防孤儿 t0 让后续延迟虚高
SEGMENT_DROPPED_MARK = "… 本句已丢弃"

_TIMEOUT_S = 30.0  # 4.7s 段实测 11s+（网络抖动），20s 余量不足
_QUEUE_MAX = 3     # 待识别句上限：满则丢最旧（尾延迟期旧句译文已无意义）
_JOIN_S = 10.0     # close() 等 worker 收尾上限（在途 HTTP 可能更久，不强等）
_DRAIN_TAIL_S = 15.0  # close 阶段1：等已入队段（含尾句）处理完的有限时间
_UNSECURE_MSG = "base_url 必须是 https://（拒绝明文发送 API key；本机地址除外）"


def pcm_to_wav(pcm: bytes, sample_rate: int = 16000,
               channels: int = 1, sample_width: int = 2) -> bytes:
    """裸 PCM → WAV 容器（/audio/transcriptions 要求可读音频格式）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(sample_width)
        w.setframerate(sample_rate)
        w.writeframes(pcm)
    return buf.getvalue()


class HttpBatchAsr:
    """OpenAI 兼容 /audio/transcriptions 客户端（无状态、线程安全只读）。"""

    def __init__(self, api_key: str, model: str,
                 base_url: str = "",
                 language: str | None = None):
        self.api_key = api_key
        self.model = (model or "").strip()
        self.base_url = (base_url or "").strip().rstrip("/")
        self.language = language  # None=自动检测

    def transcribe(self, wav_bytes: bytes) -> str:
        if not self.base_url or not self.model:
            raise TranslateError("permanent", "自定义识别引擎未配置端点或模型，请在引擎卡片填写")
        if not (self.api_key or "").strip():
            raise TranslateError("permanent", "自定义识别引擎未配置 Key")
        if not is_secure_url(self.base_url):
            raise TranslateError("permanent", _UNSECURE_MSG)
        boundary = f"----wb{uuid.uuid4().hex}"

        def field(name: str, value: str) -> bytes:
            # 非引号字段（name + value）：清 CR/LF 防报文头注入（G-安全细节）
            return (f"--{boundary}\r\nContent-Disposition: form-data; "
                    f"name=\"{name}\"\r\n\r\n"
                    f"{clean_multipart_value(value)}\r\n").encode("utf-8")

        parts: list[bytes] = [field("model", self.model)]
        if self.language:
            parts.append(field("language", self.language))
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f"name=\"file\"; filename=\"chunk.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n".encode("utf-8"))
        parts.append(wav_bytes)
        parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        req = urllib.request.Request(
            f"{self.base_url}/audio/transcriptions", data=body,
            headers={
                # header 只清 CR/LF（不动 key 内容本身，避免改坏含特殊字符的 key）
                "Authorization": f"Bearer {clean_header_value(self.api_key)}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            }, method="POST")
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
        except (urllib.error.URLError, TimeoutError) as e:
            raise TranslateError("network", str(e)) from None
        except (json.JSONDecodeError, ValueError):
            raise TranslateError("permanent", "响应不是合法 JSON（服务异常页？）") from None
        if not isinstance(data, dict):
            raise TranslateError("permanent", "响应不是 JSON 对象（服务异常？）")
        return (data.get("text") or "").strip()

    def test_connection(self) -> tuple[bool, str]:
        if not self.base_url:
            return False, "未配置 ASR 端点（base_url）"
        if not is_secure_url(self.base_url):
            return False, _UNSECURE_MSG
        if not (self.api_key or "").strip():
            return False, "未配置 ASR 引擎 Key（必填，无环境变量回退）"
        req = urllib.request.Request(
            f"{self.base_url}/models",
            headers={"Authorization": f"Bearer {clean_header_value(self.api_key)}"})
        try:
            with safe_urlopen(req, timeout=8) as resp:
                # R19-M7：200 也可能是 HTML 劫持页/网关页——校验 JSON 对象
                import json as _json
                try:
                    d = _json.loads(resp.read().decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return False, "响应不是合法 JSON（端点地址是否写错/被劫持？）"
                if not isinstance(d, dict):
                    return False, "响应不是 JSON 对象（端点异常？）"
                return True, "ASR 服务连接正常"
        except urllib.error.HTTPError as e:
            return False, from_http_status(e.code).user_message()
        except Exception as e:  # noqa: BLE001
            return False, f"网络异常: {e}"


class BatchAsrStream:
    """AsrStream 形态：吃音频帧，吐终稿句（VAD 分句 + 后台批量识别）。"""

    provider_id = ""
    display_name = "批量 ASR"
    audio_spec = AudioSpec(16000)

    def __init__(self, client, on_source, on_status, on_error,
                 sample_rate: int = 16000, retry_backoffs: tuple = (1.0, 2.0)):
        self._client = client
        self.on_source = on_source      # (speaker, text, final)
        self._status_cb = on_status
        self.on_error_cb = on_error
        self.connected = threading.Event()
        self.session_ready = threading.Event()
        self.provider_id = f"asr:{client.model}"
        self.display_name = f"批量 ASR · {client.model}"
        self._retry_backoffs = tuple(retry_backoffs)
        self._vad = VadSegmenter(
            on_speech_started=self._on_speech_started,
            on_segment=self._on_segment)
        self._sample_rate = sample_rate
        self._q: queue.Queue = queue.Queue(maxsize=_QUEUE_MAX)
        self._closing = threading.Event()   # 已请求收尾：在途重试短路
        self._closed = threading.Event()    # 彻底结束：迟到回调屏蔽
        self._thread: threading.Thread | None = None
        self._drain_tail = False            # close 第一阶段：worker 继续处理已入队段
        self.dropped = 0                    # 队列满丢弃的句数（诊断用）
        self._drop_lock = threading.Lock()  # dropped 多线程自增保护（R18 低-10）
        # R19-M7：入队与 close 的置位/投哨兵共用一把锁（旧版检查与 put 之间
        # 有窗口，新段可能插到哨兵之后被永久遗弃）
        self._gate_lock = threading.Lock()

    def _bump_dropped(self, n: int = 1) -> None:
        with self._drop_lock:
            self.dropped += n

    def _on_speech_started(self) -> None:
        # R19-M7：已关闭后迟到音频帧不得再改 UI 状态（begin_utterance）
        if not self._closed.is_set():
            _safe(self._status_cb, "🎤 检测到语音")

    # ---------- 推流线程：VAD → 入队（绝不在此做 HTTP） ----------
    def _on_segment(self, pcm: bytes) -> None:
        # R18-M3：close 已请求收尾（哨兵已/即将入队）后不再接收新段——
        # 否则推流线程（尚未 join）会把新段插在哨兵之后，worker 读到哨兵
        # 就退出，这些段被永久遗弃
        with self._gate_lock:
            if self._closed.is_set() or self._closing.is_set():
                return
            try:
                self._q.put_nowait(pcm)
                enqueued = True
            except queue.Full:
                enqueued = False
        if enqueued:
            # R20-M3 / R21 低-5：断句时刻=入队时刻；回调移出 gate 锁
            # （旧版锁内调外部回调，回调再入本模块会死锁）
            _safe(self._status_cb, "… 静音，翻译中")
            return
        dropped = 0
        with self._gate_lock:
            self._bump_dropped()
            try:
                self._q.get_nowait()        # 丢最旧（宁丢旧句，不丢新句）
                dropped += 1
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(pcm)
            except queue.Full:
                self._bump_dropped()
                dropped += 1
        # R21-M3 / 低-5：丢段即丢对应断句计时；回调在锁外
        for _ in range(dropped):
            _safe(self._status_cb, SEGMENT_DROPPED_MARK)

    # ---------- worker 线程 ----------
    def _run(self) -> None:
        while True:
            try:
                pcm = self._q.get(timeout=0.1)
            except queue.Empty:
                if self._closing.is_set():
                    return
                continue
            if pcm is None:                 # 哨兵：队列已排空
                return
            # R19-M7：close 第二阶段（_closing 置位且 _drain_tail 已清）后
            # 不再对余段发起新 HTTP；第一阶段（_drain_tail=True）仍处理
            # 已入队段（含 vad.flush 的尾句），保住末句译文。
            # R20-M1：读两标志持 gate 锁（与 close 的置位互斥）
            with self._gate_lock:
                abandon = self._closing.is_set() and not self._drain_tail
            if abandon:
                return
            try:
                self._recognize(pcm)
            except Exception as e:  # noqa: BLE001 — worker 线程不能死
                _safe(self.on_error_cb, f"识别异常（本句丢弃）: {e}")

    def _recognize(self, pcm: bytes) -> None:
        """识别一句（worker 线程）：可重试错误退避，不可重试/收尾中立即放弃。"""
        wav = pcm_to_wav(pcm, self._sample_rate)
        backoffs = self._retry_backoffs
        for attempt in range(len(backoffs) + 1):
            try:
                text = self._client.transcribe(wav)
            except TranslateError as e:
                # 429/5xx 也重试（G-审计 M2：旧版只重试 network/timeout，
                # 限流/服务端抖动直接丢句）
                if (e.retryable and attempt < len(backoffs)
                        and not self._closing.is_set()):
                    if self._closing.wait(backoffs[attempt]):
                        break               # 收尾被打断：本句不再重试
                    continue
                if not self._closing.is_set():
                    _safe(self.on_error_cb,
                          f"识别失败（本句丢弃）: {e.user_message()}")
                    _safe(self._status_cb, SEGMENT_DROPPED_MARK)  # R21-M3
                return
            except Exception as e:  # noqa: BLE001
                if not self._closing.is_set():
                    _safe(self.on_error_cb, f"识别异常（本句丢弃）: {e}")
                    _safe(self._status_cb, SEGMENT_DROPPED_MARK)  # R21-M3
                return
            if text and not self._closed.is_set() and self.on_source is not None:
                _safe(self.on_source, None, text, True)
            elif not text:
                # R21-M3：空识别（杂音/咳嗽）同样丢弃对应 t0
                _safe(self._status_cb, SEGMENT_DROPPED_MARK)
            return

    # —— AsrStream 协议 ——
    def connect(self, timeout: float = 15.0) -> bool:
        """校验配置 + 起识别 worker（HTTP 无会话，不真连网）。

        G-审计 M14：旧版无 key 也返回 True → 会话进 RUNNING，第一句才 401。
        现在缺 key / 非 https 端点直接失败并给出可读原因。"""
        if not (self._client.api_key or "").strip():
            _safe(self.on_error_cb,
                  "未配置 ASR 引擎 key：请在控制台填「识别 Key」")
            return False
        if not (self._client.base_url or "").strip():
            _safe(self.on_error_cb,
                  "未配置 ASR 端点（base_url）：请在引擎卡片填写")
            return False
        if not (self._client.model or "").strip():
            _safe(self.on_error_cb,
                  "未配置 ASR 模型：请在引擎卡片填写")
            return False
        if not is_secure_url(self._client.base_url):
            _safe(self.on_error_cb, f"ASR {_UNSECURE_MSG}")
            return False
        self._closing.clear()
        self._closed.clear()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="asr-worker")
            self._thread.start()
        self.connected.set()
        self.session_ready.set()
        return True

    def push_audio(self, pcm: bytes) -> None:
        self._vad.feed(pcm)

    def close(self) -> None:
        # R19-M7 两阶段收尾（保尾句 + 关闭期不无限打 HTTP）：
        # 阶段1：拒收新段 → flush 尾句入队 → 给 worker 有限时间处理已入队段
        #        （含尾句；_closing 置位让重试短路，_drain_tail 放行余段）
        self._vad.flush()                   # 先冲尾入队（gate 未关，尾句进得来）
        with self._gate_lock:
            # R20-M1：先置 drain_tail 再置 closing——worker 无锁读两标志，
            # 旧顺序在 set 与赋值之间的窗口会让 worker 误判"放弃余段"丢尾句
            self._drain_tail = True         # worker 仍处理已入队段（含尾句）
            self._closing.set()             # 之后 _on_segment 拒收迟到段
        t = self._thread
        if t is not None:
            t.join(timeout=_DRAIN_TAIL_S)   # 有限等待：尾句正常 8-14s
        # 阶段2：放弃余段（不再发起新 HTTP），投哨兵让 worker 退出
        with self._gate_lock:
            self._drain_tail = False
            while True:
                try:
                    self._q.put_nowait(None)
                    break
                except queue.Full:
                    try:
                        self._q.get_nowait()
                        self._bump_dropped()
                    except queue.Empty:
                        break
        if t is not None:
            t.join(timeout=2.0)
        # 阶段3：屏蔽一切迟到回调（在途 HTTP 返回后不再 emit）。
        # worker 可能经 Empty+_closing 分支先退（哨兵留在队里）——清空残留
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._closed.set()
        self.connected.clear()
        self.session_ready.clear()


def _safe(cb, *args):
    if cb is None:
        return
    try:
        cb(*args)
    except Exception:  # noqa: BLE001
        pass
