# -*- coding: utf-8 -*-
"""P3：Gemini 4 Live / DeepL Voice 一体化引擎 + 自定义 MT + 引擎卡片 UI 回归。

协议层用假 WS 消息流单测（无真 key/真连）；真连验证留给用户拿到 key 后。
"""
import base64
import json
import threading

import pytest


# ====================================================================
# Gemini Live 协议层（假 WS 消息流）
# ====================================================================
class TestGeminiLiveProtocol:
    def _client(self, **kw):
        from qwenlivetranslate.providers.gemini_live import GeminiLiveClient
        self.src, self.trn, self.err, self.disc = [], [], [], []
        c = GeminiLiveClient(
            "zh",
            lambda sp, t, f: self.src.append((t, f)),
            lambda t, f: self.trn.append((t, f)),
            lambda m: None,
            self.err.append,
            on_disconnect=lambda code, msg: self.disc.append((code, msg)),
            api_key="sk-test", **kw)
        return c

    def test_setup_complete_sets_ready(self):
        c = self._client()
        c._on_message(None, json.dumps({"setupComplete": {}}))
        assert c.session_ready.is_set()
        assert c._connect_done.is_set()

    def test_transcription_accumulates_and_finalizes(self):
        c = self._client()
        c._on_message(None, json.dumps({"setupComplete": {}}))
        c._on_message(None, json.dumps({"serverContent": {
            "inputTranscription": {"text": "Hello"}}}))
        c._on_message(None, json.dumps({"serverContent": {
            "inputTranscription": {"text": " world"}}}))
        c._on_message(None, json.dumps({"serverContent": {
            "outputTranscription": {"text": "你好"}}}))
        assert self.src[-1] == ("Hello world", False)
        assert self.trn[-1] == ("你好", False)
        # 句终
        c._on_message(None, json.dumps({"serverContent": {"turnComplete": True}}))
        assert self.src[-1] == ("Hello world", True)
        assert self.trn[-1] == ("你好", True)
        # 复位后新句从零累积
        c._on_message(None, json.dumps({"serverContent": {
            "inputTranscription": {"text": "Next"}}}))
        assert self.src[-1] == ("Next", False)

    def test_go_away_triggers_disconnect(self):
        c = self._client()
        c._on_message(None, json.dumps({"goAway": {"timeLeft": "50s"}}))
        assert self.disc and self.disc[0][0] == 1000

    def test_binary_frame_decoded(self):
        c = self._client()
        c._on_message(None, json.dumps({"setupComplete": {}}).encode("utf-8"))
        assert c.session_ready.is_set()

    def test_push_audio_base64_pcm(self):
        c = self._client()
        sent = []
        c.ws = type("WS", (), {"send": lambda self, m: sent.append(m)})()
        c.connected.set()
        c.push_audio(b"\x01\x02\x03\x04")
        msg = json.loads(sent[0])
        audio = msg["realtimeInput"]["audio"]
        assert audio["mimeType"] == "audio/pcm;rate=16000"
        assert base64.b64decode(audio["data"]) == b"\x01\x02\x03\x04"

    def test_setup_message_translation_config(self):
        c = self._client()
        c.target_lang = "de"
        sent = []
        c.ws = type("WS", (), {"send": lambda self, m: sent.append(m)})()
        c.connected.set()
        c._on_open(c.ws)
        setup = json.loads(sent[0])["setup"]
        assert setup["model"] == "models/gemini-4-live-translate"
        assert setup["generationConfig"]["translationConfig"]["targetLanguageCode"] == "de"
        assert setup["inputAudioTranscription"] == {}
        assert setup["outputAudioTranscription"] == {}

    def test_error_message_surfaced(self):
        c = self._client()
        c._on_message(None, json.dumps({"error": {"code": 400, "message": "bad"}}))
        assert any("bad" in e for e in self.err)

    def test_null_and_non_dict_ignored(self):
        c = self._client()
        c._on_message(None, "[1,2,3]")
        c._on_message(None, json.dumps({"serverContent": {
            "inputTranscription": {"text": None}}}))
        assert self.src == []


class TestGeminiEngineWrapper:
    def test_build_engine_dispatch(self):
        from qwenlivetranslate.providers import build_engine
        from qwenlivetranslate.providers.gemini_live import GeminiLiveEngine
        cfg = {"engine_mode": "integrated", "provider": "gemini_live_translate",
               "lang": "zh", "provider_configs": {}, "provider_indices": {}}
        eng = build_engine(cfg, (lambda *a: None,) * 5)
        assert isinstance(eng, GeminiLiveEngine)
        assert eng.audio_spec.sample_rate == 16000

    def test_test_connection_no_key(self):
        from qwenlivetranslate.providers.gemini_live import GeminiLiveEngine
        eng = GeminiLiveEngine("zh", lambda *a: None, lambda *a: None,
                               lambda m: None, lambda m: None, api_key="")
        ok, msg = eng.test_connection()
        assert not ok and "未配置" in msg


# ====================================================================
# DeepL Voice 协议层（假 WS 消息流）
# ====================================================================
class TestDeepLVoiceProtocol:
    def _client(self, **kw):
        from qwenlivetranslate.providers.deepl_voice import DeepLVoiceClient
        self.src, self.trn, self.err = [], [], []
        c = DeepLVoiceClient(
            "de",
            lambda sp, t, f: self.src.append((t, f)),
            lambda t, f: self.trn.append((t, f)),
            lambda m: None,
            self.err.append,
            api_key="sk-test", **kw)
        return c

    def test_on_open_ready(self):
        c = self._client()
        c._on_open(None)
        assert c.session_ready.is_set()
        assert c.connected.is_set()

    def test_source_transcript_concluded_tentative(self):
        c = self._client()
        c._on_message(None, json.dumps({"source_transcript_update": {
            "concluded": [{"text": "Hello "}], "tentative": [{"text": "wor"}]}}))
        assert self.src[-1] == ("Hello wor", False)
        c._on_message(None, json.dumps({"source_transcript_update": {
            "concluded": [{"text": "world"}], "tentative": []}}))
        assert self.src[-1] == ("Hello world", False)
        c._on_message(None, json.dumps({"end_of_source_transcript": {}}))
        assert self.src[-1] == ("Hello world", True)

    def test_target_transcript_language_filter(self):
        c = self._client()
        c._on_message(None, json.dumps({"target_transcript_update": {
            "language": "de", "concluded": [{"text": "Hallo"}], "tentative": []}}))
        assert self.trn[-1] == ("Hallo", False)
        # 非目标语种忽略
        c._on_message(None, json.dumps({"target_transcript_update": {
            "language": "fr", "concluded": [{"text": "Bonjour"}], "tentative": []}}))
        assert self.trn[-1] == ("Hallo", False)
        c._on_message(None, json.dumps({"end_of_target_transcript": {"language": "de"}}))
        assert self.trn[-1] == ("Hallo", True)

    def test_push_audio_source_media_chunk(self):
        c = self._client()
        sent = []
        c.ws = type("WS", (), {"send": lambda self, m: sent.append(m)})()
        c.connected.set()
        c.push_audio(b"\x01\x02")
        msg = json.loads(sent[0])
        assert base64.b64decode(msg["source_media_chunk"]["data"]) == b"\x01\x02"

    def test_error_surfaced(self):
        c = self._client()
        c._on_message(None, json.dumps({"error": {"message": "quota"}}))
        assert any("quota" in e for e in self.err)

    def test_session_request_fixed_vs_auto(self, monkeypatch):
        from qwenlivetranslate.providers import deepl_voice as DV
        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"streaming_url": "wss://x.deepl.com/s",
                                   "token": "tok"}).encode()

        def fake_urlopen(req, timeout=None):
            captured["body"] = json.loads(req.data.decode())
            captured["url"] = req.full_url
            return FakeResp()

        monkeypatch.setattr(DV, "safe_urlopen", fake_urlopen)
        c = self._client(source_lang="en")
        ws_url, err = c._request_session("sk-test", 5)
        assert err is None
        assert captured["body"]["source_language_mode"] == "fixed"
        assert captured["body"]["source_language"] == "en"
        assert "token=tok" in ws_url
        # auto
        c2 = self._client(source_lang="auto")
        c2._request_session("sk-test", 5)
        assert captured["body"]["source_language_mode"] == "auto"
        assert captured["body"]["source_language"] is None

    def test_free_key_uses_free_domain(self, monkeypatch):
        from qwenlivetranslate.providers import deepl_voice as DV
        captured = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"streaming_url": "wss://x/s", "token": "t"}).encode()

        monkeypatch.setattr(DV, "safe_urlopen",
                            lambda req, timeout=None: (captured.update(url=req.full_url), FakeResp())[1])
        c = self._client()
        c._request_session("abc:fx", 5)
        assert "api-free.deepl.com" in captured["url"]


class TestDeepLEngineWrapper:
    def test_build_engine_dispatch(self):
        from qwenlivetranslate.providers import build_engine
        from qwenlivetranslate.providers.deepl_voice import DeepLVoiceEngine
        cfg = {"engine_mode": "integrated", "provider": "deepl_voice",
               "lang": "de", "provider_configs": {}, "provider_indices": {}}
        eng = build_engine(cfg, (lambda *a: None,) * 5)
        assert isinstance(eng, DeepLVoiceEngine)

    def test_test_connection_no_key(self):
        from qwenlivetranslate.providers.deepl_voice import DeepLVoiceEngine
        eng = DeepLVoiceEngine("de", lambda *a: None, lambda *a: None,
                               lambda m: None, lambda m: None, api_key="")
        ok, msg = eng.test_connection()
        assert not ok and "未配置" in msg


# ====================================================================
# 自定义 MT（OpenAI 兼容）
# ====================================================================
class TestCustomMT:
    def test_custom_no_fallback_to_siliconflow(self):
        from qwenlivetranslate.providers import build_engine
        cfg = {"engine_mode": "separated", "asr_provider": "custom_openai_asr",
               "mt_provider": "custom_openai", "lang": "zh",
               "provider_configs": {"custom_openai": [
                   {"base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat", "api_key": "sk-ds"}]},
               "provider_indices": {}}
        pipe = build_engine(cfg, (lambda *a: None,) * 5)
        tr = pipe._worker.translator
        assert tr.base_url == "https://api.deepseek.com/v1"
        assert tr.model == "deepseek-chat"
        assert tr.api_key == "sk-ds"
        assert pipe._asr._client.base_url == ""
        assert pipe._asr._client.model == ""

    def test_custom_unfilled_permanent_error(self):
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        from qwenlivetranslate.providers.mt.errors import TranslateError
        tr = OpenAICompatTranslator(api_key="", model="", base_url="")
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"

    def test_custom_missing_key_permanent(self):
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        from qwenlivetranslate.providers.mt.errors import TranslateError
        tr = OpenAICompatTranslator(api_key="", model="m",
                                    base_url="https://api.example.com/v1")
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"


# ====================================================================
# 引擎卡片 UI（一体化下拉 / 引擎 Key / 自定义框显隐）
# ====================================================================
class TestEngineCardP3UI:
    def test_integrated_dropdown_has_three(self, qapp):
        import qwenlivetranslate.console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        ids = [win.cmb_engine.itemData(i) for i in range(win.cmb_engine.count())]
        assert set(ids) == {"qwen_livetranslate", "gemini_live_translate", "deepl_voice"}
        win.overlay.close(); win.close()

    def test_qwen_hides_ikey_gemini_shows(self, qapp):
        import qwenlivetranslate.console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        # 默认 qwen：引擎 Key 框隐藏
        assert not win.edit_ikey.isVisible()
        # 切 Gemini：显示
        win.cmb_engine.setCurrentIndex(win.cmb_engine.findData("gemini_live_translate"))
        qapp.processEvents()
        assert win.edit_ikey.isVisible()
        win.overlay.close(); win.close()

    def test_custom_mt_fields_visibility(self, qapp):
        """P4：分离式全部自定义——一体化隐藏，分离式下任意组合均显示识别/翻译端点与模型框。"""
        import qwenlivetranslate.console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        # 一体化模式：全部隐藏
        assert not win.edit_aurl.isVisible()
        assert not win.edit_amodel.isVisible()
        assert not win.edit_curl.isVisible()
        assert not win.edit_cmodel.isVisible()
        win.cmb_engine_mode.setCurrentIndex(1)  # separated
        qapp.processEvents()
        for a_idx in range(win.cmb_asr.count()):
            win.cmb_asr.setCurrentIndex(a_idx)
            for m_idx in range(win.cmb_mt.count()):
                win.cmb_mt.setCurrentIndex(m_idx)
                qapp.processEvents()
                assert win.edit_aurl.isVisible() and win.edit_amodel.isVisible()
                assert win.edit_curl.isVisible() and win.edit_cmodel.isVisible()
        win.overlay.close(); win.close()

    def test_integrated_key_write_and_status(self, qapp, monkeypatch):
        import qwenlivetranslate.console as C
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine.setCurrentIndex(win.cmb_engine.findData("gemini_live_translate"))
        qapp.processEvents()
        win.edit_ikey.setText("sk-gemini")
        win.edit_ikey.setModified(True)
        win._on_integrated_key_edited()
        assert win._profile_key("gemini_live_translate") == "sk-gemini"
        assert win._has_any_key()
        win.overlay.close(); win.close()

    def test_custom_field_write(self, qapp):
        import qwenlivetranslate.console as C
        import qwenlivetranslate.settings as st
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        win.cmb_mt.setCurrentIndex(win.cmb_mt.findData("custom_openai"))
        qapp.processEvents()
        win.edit_curl.setText("https://api.deepseek.com/v1")
        win.edit_curl.setModified(True)
        win.edit_cmodel.setText("deepseek-chat")
        win._on_custom_field_edited()
        prof = st.load()["provider_configs"]["custom_openai"][0]
        assert prof["base_url"] == "https://api.deepseek.com/v1"
        assert prof["model"] == "deepseek-chat"
        win.overlay.close(); win.close()

    def test_aure_hint_visibility(self, qapp):
        """P3（grill 分支②）：DeepL+auto 显示加速提示；手选源语言/换引擎隐藏。"""
        import qwenlivetranslate.console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        # 默认 qwen：提示隐藏
        assert not win.lab_aure_hint.isVisible()
        # 切 DeepL（默认 source_lang=auto）：显示
        win.cmb_engine.setCurrentIndex(win.cmb_engine.findData("deepl_voice"))
        qapp.processEvents()
        assert win.lab_aure_hint.isVisible()
        assert "Aure" in win.lab_aure_hint.text()
        # 手选源语言：隐藏（已满足加速条件，无需再提示）
        k = win.cmb_source_lang.findData("en")
        assert k >= 0
        win.cmb_source_lang.setCurrentIndex(k)
        qapp.processEvents()
        assert not win.lab_aure_hint.isVisible()
        # 切回 auto：重新显示
        win.cmb_source_lang.setCurrentIndex(win.cmb_source_lang.findData("auto"))
        qapp.processEvents()
        assert win.lab_aure_hint.isVisible()
        # 分离式模式：隐藏
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        assert not win.lab_aure_hint.isVisible()
        win.overlay.close(); win.close()
