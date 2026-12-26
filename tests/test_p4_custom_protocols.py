# -*- coding: utf-8 -*-
"""P4：分离式引擎全面自定义化（删预设，三协议兼容）桩测试。

覆盖：
- registry 注册表（2 自定义 ASR + 3 自定义 MT，4 个旧预设已删，无 defaults/env_keys）
- OpenAI / Anthropic / Gemini 三种 MT 协议请求构造、路径归一化、响应解析、错误分类、探活
- GeminiBatchAsr（复用 BatchAsrStream）请求构造、20MB 守卫、空结果、重试、探活
- 老配置幂等迁移（4 预设映射、已有值不覆盖、多档保留、一次性写回、迁后字幕链路可跑）
- Key 彻底独立（无跟随、无 env 回退、无 _same_host/_apply_same_vendor_key/_same_domain）
- 穿透装配层：build_engine 2×3 真实分派 + SeparatedPipeline 经 SessionController._wire_callbacks
- UI offscreen：下拉文案、双三件套显隐、占位提示、独立写档、状态灯、测试连接按协议探活
"""
import base64
import io
import json
import threading
import time
import urllib.error

import pytest


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _http_err(code: int, body: bytes = b"err") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://api.example.com", code, f"HTTP {code}", {}, io.BytesIO(body))


def _wait(cond, timeout=5.0, step=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return False


# ====================================================================
# Registry & 预设清理
# ====================================================================
class TestP4Registry:
    def test_separated_ids_and_labels(self):
        from qwenlivetranslate.providers import registry as reg

        asr = [(s.id, s.display_name) for s in reg.iter_by_kind("asr")]
        mt = [(s.id, s.display_name) for s in reg.iter_by_kind("mt")]
        assert asr == [
            ("custom_openai_asr", "自定义（OpenAI 兼容）"),
            ("custom_gemini_asr", "自定义（Gemini 兼容）"),
        ]
        assert mt == [
            ("custom_openai", "自定义（OpenAI 兼容）"),
            ("custom_anthropic", "自定义（Anthropic 兼容）"),
            ("custom_gemini", "自定义（Gemini 兼容）"),
        ]
        for old_id in ("siliconflow_sensevoice", "siliconflow_chat",
                       "siliconflow_hunyuan_mt", "bigmodel_glm4flash"):
            assert reg.get(old_id) is None
        for spec in reg.iter_by_kind("asr") + reg.iter_by_kind("mt"):
            assert spec.defaults == {}
            assert spec.env_keys == ()

    def test_providers_zero_pyside6(self):
        """红线：providers/ 零 PySide6 依赖。"""
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent / "src" / "qwenlivetranslate" / "providers"
        for py in root.rglob("*.py"):
            src = py.read_text(encoding="utf-8")
            assert "PySide6" not in src, f"{py.name} 引入了 PySide6"


# ====================================================================
# Anthropic MT 协议
# ====================================================================
class TestAnthropicCompatMT:
    @pytest.mark.parametrize("raw_base", [
        "https://api.anthropic.com",
        "https://api.anthropic.com/",
        "https://api.anthropic.com/v1",
        "https://api.anthropic.com/v1/",
        "https://api.anthropic.com/v1/messages",
    ])
    def test_request_shape_and_url_normalization(self, monkeypatch, raw_base):
        from qwenlivetranslate.providers.mt import anthropic_compat as AC
        captured = {}

        def fake_open(req, timeout=None):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["method"] = req.get_method()
            return _FakeResp(json.dumps({
                "content": [
                    {"type": "thinking", "thinking": "hmm"},
                    {"type": "text", "text": "你好，"},
                    {"type": "text", "text": "世界"},
                ]
            }).encode("utf-8"))

        monkeypatch.setattr(AC, "safe_urlopen", fake_open)
        tr = AC.AnthropicCompatTranslator("sk-ant\r\nX:1", "claude-sonnet-4-5", raw_base)
        out = tr.translate("Hello world", "en", "zh")
        assert out == "你好，世界"
        assert captured["method"] == "POST"
        assert captured["url"] == "https://api.anthropic.com/v1/messages"
        assert "/v1/v1" not in captured["url"]
        assert captured["headers"]["x-api-key"] == "sk-antX:1"
        assert captured["headers"]["anthropic-version"] == "2023-06-01"
        assert captured["headers"]["content-type"] == "application/json"
        body = captured["body"]
        assert body["model"] == "claude-sonnet-4-5"
        assert body["max_tokens"] == 1024
        assert "Translate" in body["system"]
        assert body["messages"] == [{"role": "user", "content": "Hello world"}]

    def test_proxy_base_with_v1(self, monkeypatch):
        from qwenlivetranslate.providers.mt import anthropic_compat as AC
        seen = {}

        def fake_open(req, timeout=None):
            seen["url"] = req.full_url
            return _FakeResp(json.dumps({"content": [{"type": "text", "text": "ok"}]}).encode())

        monkeypatch.setattr(AC, "safe_urlopen", fake_open)
        tr = AC.AnthropicCompatTranslator("sk-x", "claude-sonnet-4-5",
                                          "https://proxy.example.com/anthropic/v1")
        assert tr.translate("hi", "en", "zh") == "ok"
        assert seen["url"] == "https://proxy.example.com/anthropic/v1/messages"

    @pytest.mark.parametrize("code,kind,retryable", [
        (401, "auth", False),
        (403, "auth", False),
        (402, "quota", False),
        (429, "http", True),
        (500, "http", True),
        (503, "http", True),
        (400, "http", False),
    ])
    def test_error_classification(self, monkeypatch, code, kind, retryable):
        from qwenlivetranslate.providers.mt import anthropic_compat as AC
        from qwenlivetranslate.providers.mt.errors import TranslateError

        def fake_open(req, timeout=None):
            raise _http_err(code, b'{"error":{"message":"boom"}}')

        monkeypatch.setattr(AC, "safe_urlopen", fake_open)
        tr = AC.AnthropicCompatTranslator("sk-x", "claude-sonnet-4-5",
                                          "https://api.anthropic.com")
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == kind
        assert ei.value.retryable is retryable

    def test_validation_non_json_and_missing_text(self, monkeypatch):
        from qwenlivetranslate.providers.mt import anthropic_compat as AC
        from qwenlivetranslate.providers.mt.errors import TranslateError

        for kw in (
            dict(api_key="", model="m", base_url="https://api.anthropic.com"),
            dict(api_key="k", model="", base_url="https://api.anthropic.com"),
            dict(api_key="k", model="m", base_url=""),
            dict(api_key="k", model="m", base_url="http://remote.example.com"),
        ):
            with pytest.raises(TranslateError) as ei:
                AC.AnthropicCompatTranslator(**kw).translate("hi", "en", "zh")
            assert ei.value.kind == "permanent"

        # 回环放行 + 非 JSON / 无 text 块 → permanent
        tr = AC.AnthropicCompatTranslator("k", "m", "http://127.0.0.1:8080/v1")
        monkeypatch.setattr(AC, "safe_urlopen", lambda req, timeout=None: _FakeResp(b"<html>bad</html>"))
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"

        monkeypatch.setattr(AC, "safe_urlopen", lambda req, timeout=None: _FakeResp(
            json.dumps({"content": [{"type": "thinking", "thinking": "x"}]}).encode()))
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"

        assert tr.translate("hi", "en", "zh", is_stale=lambda: True) == ""

    def test_test_connection_probe(self, monkeypatch):
        from qwenlivetranslate.providers.mt import anthropic_compat as AC
        seen = {}

        def fake_open(req, timeout=None):
            seen["url"] = req.full_url
            seen["body"] = json.loads(req.data.decode("utf-8"))
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            return _FakeResp(json.dumps({"id": "msg_1", "content": [{"type": "text", "text": "."}]}).encode())

        monkeypatch.setattr(AC, "safe_urlopen", fake_open)
        tr = AC.AnthropicCompatTranslator("sk-ant", "claude-sonnet-4-5",
                                          "https://api.anthropic.com/v1")
        ok, msg = tr.test_connection()
        assert ok and "Anthropic" in msg
        assert seen["url"] == "https://api.anthropic.com/v1/messages"
        assert seen["body"]["max_tokens"] == 1
        assert seen["headers"]["anthropic-version"] == "2023-06-01"

        # 缺三项均失败
        assert not AC.AnthropicCompatTranslator("", "m", "https://api.anthropic.com").test_connection()[0]
        assert not AC.AnthropicCompatTranslator("k", "", "https://api.anthropic.com").test_connection()[0]
        assert not AC.AnthropicCompatTranslator("k", "m", "").test_connection()[0]

        # 非 Message JSON 不假绿
        monkeypatch.setattr(AC, "safe_urlopen", lambda req, timeout=None: _FakeResp(b'{"ok":true}'))
        assert not tr.test_connection()[0]


# ====================================================================
# Gemini MT 协议
# ====================================================================
class TestGeminiCompatMT:
    @pytest.mark.parametrize("raw_base,raw_model", [
        ("https://generativelanguage.googleapis.com", "gemini-2.5-flash"),
        ("https://generativelanguage.googleapis.com/", "gemini-2.5-flash"),
        ("https://generativelanguage.googleapis.com/v1beta", "gemini-2.5-flash"),
        ("https://generativelanguage.googleapis.com/v1beta/models", "gemini-2.5-flash"),
        ("https://generativelanguage.googleapis.com/v1beta", "models/gemini-2.5-flash"),
    ])
    def test_request_shape_and_url_normalization(self, monkeypatch, raw_base, raw_model):
        from qwenlivetranslate.providers.mt import gemini_compat as GC
        captured = {}

        def fake_open(req, timeout=None):
            captured["url"] = req.full_url
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(json.dumps({
                "candidates": [{
                    "content": {
                        "parts": [{"text": "译文"}, {"inlineData": {}}, {"text": "内容"}]
                    }
                }]
            }).encode("utf-8"))

        monkeypatch.setattr(GC, "safe_urlopen", fake_open)
        tr = GC.GeminiCompatTranslator("sk-gem\r\nBad:1", raw_model, raw_base)
        out = tr.translate("source line", "en", "zh")
        assert out == "译文内容"
        assert captured["url"] == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-2.5-flash:generateContent"
        )
        assert captured["headers"]["x-goog-api-key"] == "sk-gemBad:1"
        assert captured["headers"]["content-type"] == "application/json"
        txt_part = captured["body"]["contents"][0]["parts"][0]["text"]
        assert "Translate" in txt_part and "source line" in txt_part

    @pytest.mark.parametrize("code,kind,retryable", [
        (401, "auth", False),
        (403, "auth", False),
        (429, "http", True),
        (500, "http", True),
    ])
    def test_error_classification(self, monkeypatch, code, kind, retryable):
        from qwenlivetranslate.providers.mt import gemini_compat as GC
        from qwenlivetranslate.providers.mt.errors import TranslateError

        monkeypatch.setattr(GC, "safe_urlopen", lambda req, timeout=None: (_ for _ in ()).throw(_http_err(code)))
        tr = GC.GeminiCompatTranslator("sk-gem", "gemini-2.5-flash",
                                       "https://generativelanguage.googleapis.com")
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == kind and ei.value.retryable is retryable

    def test_validation_and_malformed(self, monkeypatch):
        from qwenlivetranslate.providers.mt import gemini_compat as GC
        from qwenlivetranslate.providers.mt.errors import TranslateError

        for kw in (
            dict(api_key="", model="m", base_url="https://generativelanguage.googleapis.com"),
            dict(api_key="k", model="", base_url="https://generativelanguage.googleapis.com"),
            dict(api_key="k", model="m", base_url=""),
            dict(api_key="k", model="m", base_url="http://evil.example.com"),
        ):
            with pytest.raises(TranslateError) as ei:
                GC.GeminiCompatTranslator(**kw).translate("hi", "en", "zh")
            assert ei.value.kind == "permanent"

        tr = GC.GeminiCompatTranslator("k", "gemini-2.5-flash",
                                       "https://generativelanguage.googleapis.com")
        monkeypatch.setattr(GC, "safe_urlopen", lambda req, timeout=None: _FakeResp(b'{"candidates":[]}'))
        with pytest.raises(TranslateError) as ei:
            tr.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"

    def test_test_connection_models_get(self, monkeypatch):
        from qwenlivetranslate.providers.mt import gemini_compat as GC
        seen = {}

        def fake_open(req, timeout=None):
            seen["url"] = req.full_url
            return _FakeResp(json.dumps({"models": [{"name": "m1"}, {"name": "m2"}]}).encode())

        monkeypatch.setattr(GC, "safe_urlopen", fake_open)
        tr = GC.GeminiCompatTranslator("sk-gem", "gemini-2.5-flash",
                                       "https://generativelanguage.googleapis.com/v1beta")
        ok, msg = tr.test_connection()
        assert ok and "2 个模型" in msg
        assert seen["url"] == "https://generativelanguage.googleapis.com/v1beta/models?key=sk-gem"

        monkeypatch.setattr(GC, "safe_urlopen", lambda req, timeout=None: _FakeResp(b"[]"))
        assert not tr.test_connection()[0]
        assert not GC.GeminiCompatTranslator("", "m", "https://generativelanguage.googleapis.com").test_connection()[0]


# ====================================================================
# OpenAI MT 默认空值 & 请求构造
# ====================================================================
class TestOpenAICompatP4:
    def test_default_base_url_empty_and_request_shape(self, monkeypatch):
        from qwenlivetranslate.providers.mt import openai_compat as OC
        from qwenlivetranslate.providers.mt.errors import TranslateError

        empty = OC.OpenAICompatTranslator("sk-x", "gpt-4o-mini")
        assert empty.base_url == ""
        with pytest.raises(TranslateError) as ei:
            empty.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"

        seen = {}

        def fake_open(req, timeout=None):
            seen["url"] = req.full_url
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            seen["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(json.dumps({
                "choices": [{"message": {"content": "<think>t</think>你好"}}]
            }).encode("utf-8"))

        monkeypatch.setattr(OC, "safe_urlopen", fake_open)
        tr = OC.OpenAICompatTranslator("sk-oai", "gpt-4o-mini", "https://api.openai.com/v1/")
        assert tr.translate("hello", "en", "zh") == "你好"
        assert seen["url"] == "https://api.openai.com/v1/chat/completions"
        assert seen["headers"]["authorization"] == "Bearer sk-oai"
        assert seen["body"]["model"] == "gpt-4o-mini"


# ====================================================================
# Gemini Batch ASR（复用 BatchAsrStream）
# ====================================================================
class TestGeminiBatchAsr:
    def test_request_shape_and_inline_wav(self, monkeypatch):
        from qwenlivetranslate.providers.asr import gemini_batch as GB
        seen = {}

        def fake_open(req, timeout=None):
            seen["url"] = req.full_url
            seen["headers"] = {k.lower(): v for k, v in req.header_items()}
            seen["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp(json.dumps({
                "candidates": [{"content": {"parts": [{"text": "Hello Gemini ASR"}]}}]
            }).encode("utf-8"))

        monkeypatch.setattr(GB, "safe_urlopen", fake_open)
        client = GB.GeminiBatchAsr(
            "sk-gem", "gemini-2.5-flash",
            "https://generativelanguage.googleapis.com/v1beta")
        wav = b"RIFFfakewavbytes"
        assert client.transcribe(wav) == "Hello Gemini ASR"
        assert seen["url"] == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-2.5-flash:generateContent"
        )
        assert seen["headers"]["x-goog-api-key"] == "sk-gem"
        parts = seen["body"]["contents"][0]["parts"]
        assert parts[0] == {
            "text": "Transcribe the speech in this audio. Output only the transcript text, no commentary."
        }
        assert parts[1]["inline_data"]["mime_type"] == "audio/wav"
        assert base64.b64decode(parts[1]["inline_data"]["data"]) == wav

    def test_oversized_payload_rejected_permanent(self):
        from qwenlivetranslate.providers.asr import gemini_batch as GB
        from qwenlivetranslate.providers.mt.errors import TranslateError

        client = GB.GeminiBatchAsr("sk-gem", "gemini-2.5-flash",
                                   "https://generativelanguage.googleapis.com")
        # 16MB raw WAV → base64 ≈ 21.3MB > 20MB
        with pytest.raises(TranslateError) as ei:
            client.transcribe(b"\x00" * (16 * 1024 * 1024))
        assert ei.value.kind == "permanent" and "20MB" in ei.value.detail

    def test_reuses_batch_asr_stream_retry_and_empty_drop(self, monkeypatch):
        from qwenlivetranslate.providers.asr import gemini_batch as GB
        from qwenlivetranslate.providers.asr.http_batch import (
            BatchAsrStream, SEGMENT_DROPPED_MARK,
        )
        calls = {"n": 0}

        def fake_open(req, timeout=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise _http_err(429)
            if calls["n"] == 2:
                return _FakeResp(json.dumps({
                    "candidates": [{"content": {"parts": [{"text": "Recovered"}]}}]
                }).encode())
            return _FakeResp(json.dumps({"candidates": [{"content": {}}]}).encode())

        monkeypatch.setattr(GB, "safe_urlopen", fake_open)
        srcs, statuses, errs = [], [], []
        client = GB.GeminiBatchAsr("sk-gem", "gemini-2.5-flash",
                                   "https://generativelanguage.googleapis.com")
        stream = BatchAsrStream(client, lambda sp, t, f: srcs.append(t),
                                statuses.append, errs.append,
                                retry_backoffs=(0.01,))
        assert stream.connect()
        stream._on_segment(b"\x00" * 320)
        assert _wait(lambda: srcs == ["Recovered"], timeout=3)
        assert calls["n"] == 2 and errs == []
        stream._on_segment(b"\x00" * 320)
        assert _wait(lambda: SEGMENT_DROPPED_MARK in statuses, timeout=3)
        stream.close()


# ====================================================================
# 老配置迁移 + 幂等 + 迁后链路可跑
# ====================================================================
class TestP4LegacyMigration:
    @pytest.mark.parametrize("old_mt,exp_url,exp_model", [
        ("siliconflow_chat", "https://api.siliconflow.cn/v1", "Qwen/Qwen2.5-7B-Instruct"),
        ("siliconflow_hunyuan_mt", "https://api.siliconflow.cn/v1", "tencent/Hunyuan-MT-7B"),
        ("bigmodel_glm4flash", "https://open.bigmodel.cn/api/paas/v4", "glm-4.7-flash"),
    ])
    def test_migrate_all_legacy_presets_and_idempotent(self, old_mt, exp_url, exp_model):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "engine_mode": "separated",
            "asr_provider": "siliconflow_sensevoice",
            "mt_provider": old_mt,
            "provider_configs": {
                "siliconflow_sensevoice": [{"api_key": "sk-sf"}],
                old_mt: [{"api_key": "sk-mt"}],
            },
            "provider_indices": {"siliconflow_sensevoice": 0, old_mt: 0},
        }), encoding="utf-8")

        d1 = st.load()
        assert d1["asr_provider"] == "custom_openai_asr"
        assert d1["mt_provider"] == "custom_openai"
        pc = d1["provider_configs"]
        assert "siliconflow_sensevoice" not in pc
        assert old_mt not in pc
        assert pc["custom_openai_asr"][0] == {
            "api_key": "sk-sf",
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "FunAudioLLM/SenseVoiceSmall",
        }
        assert pc["custom_openai"][0] == {
            "api_key": "sk-mt",
            "base_url": exp_url,
            "model": exp_model,
        }
        # 已写回磁盘
        raw_disk = json.loads(st.SETTINGS_PATH.read_text(encoding="utf-8"))
        assert raw_disk["asr_provider"] == "custom_openai_asr"
        assert raw_disk["mt_provider"] == "custom_openai"
        assert "siliconflow_sensevoice" not in raw_disk["provider_configs"]
        assert old_mt not in raw_disk["provider_configs"]

        # 幂等：二次 load 不再写盘
        mtime_before = st.SETTINGS_PATH.stat().st_mtime_ns
        d2 = st.load()
        assert d2 == d1
        assert st.SETTINGS_PATH.stat().st_mtime_ns == mtime_before

    def test_migration_preserves_existing_values(self):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "asr_provider": "siliconflow_sensevoice",
            "mt_provider": "siliconflow_chat",
            "provider_configs": {
                "siliconflow_sensevoice": [{
                    "api_key": "sk-sf",
                    "base_url": "https://proxy.asr/v1",
                    "model": "my-asr-model",
                }],
                "siliconflow_chat": [{
                    "api_key": "sk-mt",
                    "base_url": "https://proxy.mt/v1",
                }],
            },
        }), encoding="utf-8")
        d = st.load()
        assert d["provider_configs"]["custom_openai_asr"][0] == {
            "api_key": "sk-sf",
            "base_url": "https://proxy.asr/v1",
            "model": "my-asr-model",
        }
        assert d["provider_configs"]["custom_openai"][0] == {
            "api_key": "sk-mt",
            "base_url": "https://proxy.mt/v1",
            "model": "Qwen/Qwen2.5-7B-Instruct",
        }

    def test_migration_inherits_sf_key_only_when_mt_profile_absent(self):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "engine_mode": "separated",
            "asr_provider": "siliconflow_sensevoice",
            "mt_provider": "siliconflow_hunyuan_mt",
            "provider_configs": {
                "siliconflow_sensevoice": [{"api_key": "sk-sf-shared"}],
            },
        }), encoding="utf-8")
        d = st.load()
        assert d["provider_configs"]["custom_openai_asr"][0]["api_key"] == "sk-sf-shared"
        assert d["provider_configs"]["custom_openai"][0]["api_key"] == "sk-sf-shared"
        assert d["provider_configs"]["custom_openai"][0]["model"] == "tencent/Hunyuan-MT-7B"

        # 显式存在空 api_key 档时不得覆写
        st.SETTINGS_PATH.write_text(json.dumps({
            "engine_mode": "separated",
            "asr_provider": "siliconflow_sensevoice",
            "mt_provider": "siliconflow_chat",
            "provider_configs": {
                "siliconflow_sensevoice": [{"api_key": "sk-sf-shared"}],
                "siliconflow_chat": [{"api_key": ""}],
            },
        }), encoding="utf-8")
        d2 = st.load()
        assert d2["provider_configs"]["custom_openai"][0]["api_key"] == ""

    def test_migrated_legacy_config_runs_full_subtitle_pipeline(self, monkeypatch):
        """验收场景：老 settings.json 加载迁移后直接进 build_engine + SeparatedPipeline 跑通。"""
        from qwenlivetranslate import controller as CTRL
        from qwenlivetranslate import settings as st
        from qwenlivetranslate.providers import build_engine
        from qwenlivetranslate.providers.asr import http_batch as HB
        from qwenlivetranslate.providers.mt import openai_compat as OC

        st.SETTINGS_PATH.write_text(json.dumps({
            "engine_mode": "separated",
            "source_lang": "en",
            "lang": "zh",
            "asr_provider": "siliconflow_sensevoice",
            "mt_provider": "siliconflow_chat",
            "provider_configs": {
                "siliconflow_sensevoice": [{"api_key": "sk-sf"}],
                "siliconflow_chat": [{"api_key": "sk-sf"}],
            },
        }), encoding="utf-8")

        monkeypatch.setattr(HB, "safe_urlopen", lambda req, timeout=None: _FakeResp(
            json.dumps({"text": "Good morning"}).encode("utf-8")))
        monkeypatch.setattr(OC, "safe_urlopen", lambda req, timeout=None: _FakeResp(
            json.dumps({"choices": [{"message": {"content": "早上好"}}]}).encode("utf-8")))

        events = []
        ctrl = CTRL.SessionController(on_event=lambda k, p: events.append((k, p)))
        eng = build_engine(st.load(), ctrl._wire_callbacks())
        assert eng.connect()
        eng._asr._on_segment(b"\x00" * 320)
        assert _wait(lambda: any(k == "translation" for k, _ in events), timeout=3)
        eng.close()
        assert ("source", (None, "Good morning", True, 1)) in events
        assert ("translation", ("早上好", True, 1)) in events


# ====================================================================
# 穿透装配层：build_engine 2×3 分派 + 真实链路
# ====================================================================
class TestP4BuildEngineDispatch:
    @pytest.mark.parametrize("asr_pid,asr_cls_name", [
        ("custom_openai_asr", "HttpBatchAsr"),
        ("custom_gemini_asr", "GeminiBatchAsr"),
    ])
    @pytest.mark.parametrize("mt_pid,mt_cls_name", [
        ("custom_openai", "OpenAICompatTranslator"),
        ("custom_anthropic", "AnthropicCompatTranslator"),
        ("custom_gemini", "GeminiCompatTranslator"),
    ])
    def test_build_engine_dispatches_all_six_combos(self, asr_pid, asr_cls_name, mt_pid, mt_cls_name):
        from qwenlivetranslate.providers import build_engine
        cfg = {
            "engine_mode": "separated",
            "asr_provider": asr_pid,
            "mt_provider": mt_pid,
            "source_lang": "en",
            "lang": "zh",
            "provider_configs": {
                asr_pid: [{"base_url": "https://asr.example.com", "model": "am", "api_key": "ak"}],
                mt_pid: [{"base_url": "https://mt.example.com", "model": "mm", "api_key": "mk"}],
            },
            "provider_indices": {},
        }
        pipe = build_engine(cfg, (lambda *a: None,) * 5)
        assert type(pipe._asr._client).__name__ == asr_cls_name
        assert type(pipe._worker.translator).__name__ == mt_cls_name
        assert pipe._asr._client.api_key == "ak"
        assert pipe._worker.translator.api_key == "mk"

    def test_gemini_asr_plus_anthropic_mt_end_to_end(self, monkeypatch):
        from qwenlivetranslate import controller as CTRL
        from qwenlivetranslate.providers import build_engine
        from qwenlivetranslate.providers.asr import gemini_batch as GB
        from qwenlivetranslate.providers.mt import anthropic_compat as AC
        from qwenlivetranslate.providers.mt import gemini_compat as GC

        monkeypatch.setattr(GB, "safe_urlopen", lambda req, timeout=None: _FakeResp(
            json.dumps({"candidates": [{"content": {"parts": [{"text": "Hello team"}]}}]}).encode()))
        monkeypatch.setattr(AC, "safe_urlopen", lambda req, timeout=None: _FakeResp(
            json.dumps({"content": [{"type": "text", "text": "大家好"}]}).encode()))
        monkeypatch.setattr(GC, "safe_urlopen", lambda req, timeout=None: _FakeResp(
            json.dumps({"models": [{"name": "gemini-2.5-flash"}]}).encode()))

        cfg = {
            "engine_mode": "separated",
            "asr_provider": "custom_gemini_asr",
            "mt_provider": "custom_anthropic",
            "source_lang": "en",
            "lang": "zh",
            "provider_configs": {
                "custom_gemini_asr": [{
                    "base_url": "https://generativelanguage.googleapis.com",
                    "model": "gemini-2.5-flash", "api_key": "sk-g",
                }],
                "custom_anthropic": [{
                    "base_url": "https://api.anthropic.com",
                    "model": "claude-sonnet-4-5", "api_key": "sk-a",
                }],
            },
            "provider_indices": {},
        }
        events = []
        ctrl = CTRL.SessionController(on_event=lambda k, p: events.append((k, p)))
        pipe = build_engine(cfg, ctrl._wire_callbacks())
        ok, probe_msg = pipe.test_connection()
        assert ok and "Gemini" in probe_msg and "Anthropic" in probe_msg
        assert pipe.connect()
        pipe._asr._on_segment(b"\x00" * 320)
        assert _wait(lambda: any(k == "translation" for k, _ in events), timeout=3)
        pipe.close()
        assert ("source", (None, "Hello team", True, 1)) in events
        assert ("translation", ("大家好", True, 1)) in events


# ====================================================================
# UI offscreen：双三件套显隐/占位/独立写档/状态灯/测试连接
# ====================================================================
class TestP4EngineCardUI:
    def test_dropdowns_placeholders_and_independent_writes(self, qapp):
        from qwenlivetranslate import console as C
        from qwenlivetranslate import settings as st

        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine_mode.setCurrentIndex(1)  # separated
        qapp.processEvents()

        # 下拉文案
        asr_labels = [win.cmb_asr.itemText(i) for i in range(win.cmb_asr.count())]
        mt_labels = [win.cmb_mt.itemText(i) for i in range(win.cmb_mt.count())]
        assert asr_labels == ["自定义（OpenAI 兼容）", "自定义（Gemini 兼容）"]
        assert mt_labels == [
            "自定义（OpenAI 兼容）",
            "自定义（Anthropic 兼容）",
            "自定义（Gemini 兼容）",
        ]

        # OpenAI 占位
        assert "api.openai.com/v1" in win.edit_aurl.placeholderText()
        assert "api.openai.com/v1" in win.edit_curl.placeholderText()
        assert "gpt-4o-mini" in win.edit_cmodel.placeholderText()

        # 填 OpenAI ASR 三件套 → 状态灯仍缺翻译
        win.edit_aurl.setText("https://api.openai.com/v1")
        win.edit_aurl.setModified(True)
        win.edit_amodel.setText("whisper-1")
        win.edit_amodel.setModified(True)
        win._on_asr_field_edited()
        win.edit_ekey.setText("sk-oai-asr")
        win.edit_ekey.setModified(True)
        win._on_engine_key_edited()
        ok, txt = win._key_status()
        assert not ok and "翻译" in txt and "识别" not in txt

        # 切到 Anthropic MT → 检查占位并填三件套 → 变绿
        win.cmb_mt.setCurrentIndex(win.cmb_mt.findData("custom_anthropic"))
        qapp.processEvents()
        assert "api.anthropic.com" in win.edit_curl.placeholderText()
        assert "claude-sonnet-4-5" in win.edit_cmodel.placeholderText()
        assert not win.edit_mkey.isReadOnly()
        win.edit_curl.setText("https://api.anthropic.com")
        win.edit_curl.setModified(True)
        win.edit_cmodel.setText("claude-sonnet-4-5")
        win.edit_cmodel.setModified(True)
        win._on_custom_field_edited()
        win.edit_mkey.setText("sk-ant-mt")
        win.edit_mkey.setModified(True)
        win._on_mt_key_edited()
        ok, txt = win._key_status()
        assert ok and "就绪" in txt

        # 切到 Gemini ASR → 空框 + 官方占位 + 状态灯红（缺识别）
        win.cmb_asr.setCurrentIndex(win.cmb_asr.findData("custom_gemini_asr"))
        qapp.processEvents()
        assert win.edit_aurl.text() == ""
        assert "generativelanguage.googleapis.com" in win.edit_aurl.placeholderText()
        assert "gemini-2.5-flash" in win.edit_amodel.placeholderText()
        ok, txt = win._key_status()
        assert not ok and "识别" in txt and "翻译" not in txt

        # 切回 OpenAI ASR → 原档完整保留，未串写
        win.cmb_asr.setCurrentIndex(win.cmb_asr.findData("custom_openai_asr"))
        qapp.processEvents()
        assert win.edit_aurl.text() == "https://api.openai.com/v1"
        assert win.edit_amodel.text() == "whisper-1"
        assert win.edit_ekey.text() == "sk-oai-asr"

        pc = st.load()["provider_configs"]
        assert pc["custom_openai_asr"][0]["api_key"] == "sk-oai-asr"
        assert pc["custom_anthropic"][0]["api_key"] == "sk-ant-mt"
        assert "custom_gemini_asr" not in pc
        win.overlay.close(); win.close()
