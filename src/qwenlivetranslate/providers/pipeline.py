"""分离式 ASR + MT 组合管线：缝合成统一 LiveEngine 门面。

controller 只见 SeparatedPipeline（与 QwenEngine 同构）：
- push_audio → BatchAsrStream（VAD 分句 + 后台批量识别）
- 识别终稿 on_source → 分配 utt_id → 直通 UI（带 ID）+ 提交 TranslationWorker
- worker 译文（带同一 utt_id）→ on_translation(final=True, utt_id=...)
- 翻译失败不拆会话（ASR 原文继续显示）；状态行提示经 on_status

utt_id（G-审计 H6）：递增整数贯穿 source→submit→translation。MT 可能因
队列满/过期/401/重试耗尽丢句——旧实现 console 用 FIFO 配对，丢一句后
后续全部原文/译文错位（生词本释义也错配）。带 ID 后 console 按 ID 精确
配对：译文到达时找不到同 ID 原文就留空（宁缺勿错）。

close() 顺序（G-审计 H3）：先停 ASR 输入并 flush 出尾句（此时 worker 仍
活着，尾句能入队翻译）→ drain 等在途译完 → 最后停 worker。
"""

from __future__ import annotations

import threading

from .base import AudioSpec, EngineCaps, LiveEngine
from .sigutil import accepts_positional
from .translation_worker import TranslationWorker


def _safe_cb(cb, *args):
    if cb is None:
        return
    try:
        cb(*args)
    except Exception:  # noqa: BLE001
        pass


class SeparatedPipeline(LiveEngine):
    provider_id = "separated_pipeline"
    display_name = "分离式组合（ASR + 翻译）"
    caps = EngineCaps(streaming_asr=False, streaming_translation=False,
                      transport="hybrid")

    def __init__(self, asr_stream, translator, callbacks, source_lang="auto",
                 target_lang="zh"):
        """asr_stream: BatchAsrStream；translator: OpenAICompatTranslator 系；
        callbacks: (on_source, on_translation, on_status, on_error, on_disconnect)"""
        on_source, on_translation, on_status, on_error, on_disconnect = callbacks
        self.on_error = on_error
        self._on_disconnect = on_disconnect
        self._asr = asr_stream
        self._worker = TranslationWorker(
            translator, self._on_worker_translation, on_error,
            source_lang=source_lang, target_lang=target_lang)
        # ASR 终稿：直通 UI + 入翻译队列
        self._asr.on_source = self._on_asr_final
        self._on_ui_source = on_source
        self._on_ui_translation = on_translation
        # 老回调（3 元/2 元）没有 utt_id 形参 → 退化回不带 ID 的调用
        self._src_ui_takes_id = accepts_positional(on_source, 4)
        self._trn_ui_takes_id = accepts_positional(on_translation, 3)
        self._id_lock = threading.Lock()
        self._next_utt_id = 0
        self.connected = asr_stream.connected
        self.session_ready = asr_stream.session_ready
        self.audio_spec = getattr(asr_stream, "audio_spec", AudioSpec(16000))
        self.display_name = (f"{getattr(asr_stream, 'display_name', 'ASR')} + "
                             f"{getattr(translator, 'model', 'MT')}")

    def _new_utt_id(self) -> int:
        with self._id_lock:
            self._next_utt_id += 1
            return self._next_utt_id

    def _on_asr_final(self, speaker, text, final):
        if final and text:
            uid = self._new_utt_id()
            if self._src_ui_takes_id:
                self._on_ui_source(speaker, text, final, uid)
            else:
                self._on_ui_source(speaker, text, final)
            self._worker.submit(text, uid)
            # 句终分段（与 qwen 路径的 finalize_src_utterance 对齐由
            # console 的 on_source(final=True) 分支处理）

    def _on_worker_translation(self, text, final, utt_id=None):
        if self._trn_ui_takes_id:
            self._on_ui_translation(text, final, utt_id)
        else:
            self._on_ui_translation(text, final)

    # —— LiveEngine 协议 ——
    def connect(self, timeout: float = 15.0) -> bool:
        ok = self._asr.connect(timeout=timeout)
        if not ok:
            return False
        # R21-M4：MT 侧对称预检（旧版只查 ASR——跨厂商漏填翻译 key 照常
        # RUNNING，每句翻译逐句 401 重复发无效外网请求）。
        # 只预检有 base_url/api_key 属性的 HTTP 翻译器；
        # 测试桩/自定义 translator 无这些属性时跳过（鸭子类型兼容）。
        tr = self._worker.translator
        if hasattr(tr, "base_url") and hasattr(tr, "api_key"):
            from .netutil import is_secure_url
            if not (tr.base_url or "").strip():
                _safe_cb(self.on_error, "未配置翻译端点（base_url）：请在引擎卡片填写")
                self._asr.close()
                return False
            if not is_secure_url(tr.base_url):
                _safe_cb(self.on_error, "翻译 base_url 必须是 https://（本机地址除外）")
                self._asr.close()
                return False
            if hasattr(tr, "model") and not (tr.model or "").strip():
                _safe_cb(self.on_error, "未配置翻译模型：请在引擎卡片填写")
                self._asr.close()
                return False
            if not (tr.api_key or "").strip():
                # 本机回环无 key 服务（Ollama 等）放行
                import urllib.parse as _up
                host = (_up.urlsplit(tr.base_url).hostname or "").lower()
                if host not in ("localhost", "127.0.0.1", "::1"):
                    _safe_cb(self.on_error,
                             "未配置翻译引擎 key：请在控制台填「翻译 Key」")
                    self._asr.close()
                    return False
        self._worker.start()
        return True

    def push_audio(self, pcm: bytes) -> None:
        self._asr.push_audio(pcm)

    def close(self) -> None:
        # G-审计 H3：顺序必须是 停输入→flush→drain→停 worker。
        # 旧实现先 _worker.stop() 再 _asr.close()：close 里 vad.flush 吐出的
        # 最后一句 submit 进已停的 worker 被静默丢弃（末句译文永久丢失）。
        self._asr.close()                   # 停输入 + flush 尾句入队 + join ASR worker
        self._worker.drain(timeout=6.0)     # 等在途译文写完（超时即停，不无限拖关闭）
        self._worker.stop()

    def test_connection(self) -> tuple[bool, str]:
        """两侧组件各自探活，汇总为一条消息。"""
        ok1, msg1 = self._asr._client.test_connection()
        ok2, msg2 = self._worker.translator.test_connection()
        ok = ok1 and ok2
        return ok, f"识别: {msg1} | 翻译: {msg2}"
