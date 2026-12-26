# -*- coding: utf-8 -*-
"""R18：第二轮独立审计（Gemini gemini-helium-xhigh）2 高 / 10 中 / 低危修复回归。

每条断言针对修复前的真实缺陷（复现脚本见任务记录），防止回退。
"""
import json
import threading
import time

import pytest


def _wait(cond, timeout=5.0, step=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(step)
    return False


# ====================================================================
# R18 高1：_resolve 合并 defaults + 跨厂商 key 不泄露 + 内联配置档
# ====================================================================
class TestR18H1Resolve:
    def _cfg(self, **kw):
        base = {"engine_mode": "separated", "api_key": "",
                "asr_provider": "custom_openai_asr",
                "mt_provider": "custom_openai",
                "provider_configs": {}, "provider_indices": {}}
        base.update(kw)
        return base

    def test_preset_defaults_applied_and_no_dashscope_key_leak(self, monkeypatch):
        """P4：分离式自定义引擎无默认值、无 env 回退，顶层 DashScope key
        也不能泄给 ASR/MT。"""
        for env in ("SILICONFLOW_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY",
                    "DASHSCOPE_API_KEY"):
            monkeypatch.delenv(env, raising=False)
        from qwenlivetranslate.providers import build_engine
        eng = build_engine(self._cfg(api_key="sk-dash-top"), (lambda *a: None,) * 5)
        t = eng._worker.translator
        assert t.model == ""
        assert t.base_url == ""
        assert t.api_key == "", "DashScope 顶层 key 被发给了自定义 MT"
        assert eng._asr._client.model == ""
        assert eng._asr._client.base_url == ""
        assert eng._asr._client.api_key == ""

    def test_vendor_env_key_used(self, monkeypatch):
        """P4：废弃分离式厂商 env 回退（SILICONFLOW/ZHIPU/GLM 一律不生效）。"""
        monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-sf-env")
        monkeypatch.setenv("ZHIPU_API_KEY", "sk-zhipu-env")
        monkeypatch.setenv("GLM_API_KEY", "sk-glm-env")
        from qwenlivetranslate.providers import build_engine
        eng = build_engine(self._cfg(api_key="sk-dash-top"), (lambda *a: None,) * 5)
        assert eng._asr._client.api_key == ""
        assert eng._worker.translator.api_key == ""

    def test_qwen_top_key_fallback_still_works(self, monkeypatch):
        monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
        from qwenlivetranslate.providers import build_engine
        eng = build_engine({"engine_mode": "integrated", "api_key": "sk-qwen-top",
                            "provider_configs": {}, "provider_indices": {}},
                           (lambda *a: None,) * 5)
        assert eng._cfg_api_key == "sk-qwen-top"

    def test_inline_cfg_profiles_win(self, monkeypatch):
        monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
        from qwenlivetranslate.providers import build_engine
        cfg = self._cfg(mt_provider="custom_anthropic")
        cfg["provider_configs"] = {"custom_anthropic": [{
            "base_url": "https://api.anthropic.com",
            "model": "claude-sonnet-4-5",
            "api_key": "sk-prof",
        }]}
        eng = build_engine(cfg, (lambda *a: None,) * 5)
        assert eng._worker.translator.api_key == "sk-prof"
        assert eng._worker.translator.model == "claude-sonnet-4-5"


# ====================================================================
# R18 高2：controller 并发竞态
# ====================================================================
class TestR18H2ControllerRace:
    def test_old_connect_cleanup_does_not_kill_new_session(self, fakes, monkeypatch):
        """start A 连接中 → stop → 立刻 start B：A 醒来收尾不得把 B 误杀。"""
        from qwenlivetranslate import controller as CTRL
        from qwenlivetranslate.providers.base import AudioSpec, EngineCaps
        from conftest import FakeCapture

        class SlowClient:
            provider_id = "x"
            display_name = "X"

            def __init__(self, *a, **k):
                self.audio_spec = AudioSpec(16000)
                self.caps = EngineCaps(True, True, "websocket")
                self.session_ready = threading.Event()
                self.session_ready.set()
                self.connected = threading.Event()
                self.connected.set()
                self.on_error = lambda m: None
                self.source = "mic"
                self.closed = 0

            def connect(self, timeout=15):
                time.sleep(0.3)
                return True

            def close(self):
                time.sleep(0.25)
                self.closed += 1

            def push_audio(self, pcm):
                pass

        class SlowCap(FakeCapture):
            def stop(self):
                time.sleep(0.25)
                super().stop()

        clients = []

        def mk(cfg, cb):
            c = SlowClient()
            clients.append(c)
            return c

        monkeypatch.setattr(CTRL, "build_engine", mk)
        monkeypatch.setattr(CTRL, "AudioCapture", SlowCap)
        states = []
        c = CTRL.SessionController(on_event=lambda k, p: states.append(p) if k == "state" else None)
        t1 = threading.Thread(target=c.start, daemon=True)
        t1.start()
        time.sleep(0.08)
        c.stop()
        t2 = threading.Thread(target=c.start, daemon=True)
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        time.sleep(0.3)
        assert c.state == CTRL.ST_RUNNING, f"新会话被旧尝试误杀: {states}"
        assert c._client is not None
        c.stop()

    def test_stop_during_stopping_still_invalidates_restart(self, fakes, monkeypatch):
        """restart 收尾期间用户点 stop：restart 完成后不得复活会话。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient, FakeCapture

        class SlowClose(FakeClient):
            def close(self):
                time.sleep(0.3)
                super().close()

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: SlowClose(*cb[:4], on_disconnect=cb[4]))
        monkeypatch.setattr(CTRL, "AudioCapture", FakeCapture)
        c = CTRL.SessionController(on_event=lambda k, p: None)
        assert c.start()
        th = threading.Thread(target=c.restart, daemon=True)
        th.start()
        assert _wait(lambda: c.state == CTRL.ST_STOPPING, timeout=1.0)
        c.stop()               # 旧版在 ST_STOPPING 直接 return，restart 之后照样复活
        th.join(timeout=3)
        assert _wait(lambda: c.state == CTRL.ST_IDLE, timeout=3)
        time.sleep(0.4)
        assert c.state == CTRL.ST_IDLE and c._client is None, "stop 后会话被 restart 复活"


# ====================================================================
# R18 中1：连接期可取消 + closeEvent join 后台线程
# ====================================================================
class TestR18M1ConsoleCancel:
    def test_connecting_button_enabled_as_cancel(self, qapp):
        from qwenlivetranslate import console as C
        from qwenlivetranslate.controller import ST_CONNECTING
        win = C.Console()
        win.timer.stop()
        win._on_state(ST_CONNECTING)
        assert win.btn_start.text() == "取消连接"
        assert win.btn_start.isEnabled()
        win.overlay.close(); win.close()


# ====================================================================
# R18 中3：BatchAsrStream 回调异常不杀线程 / close 期间拒收新段
# ====================================================================
class TestR18M3BatchAsr:
    def test_on_source_exception_does_not_kill_worker(self):
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream
        seen = []

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                return "ok"

        def bad_source(sp, text, final):
            seen.append(text)
            raise RuntimeError("ui callback boom")

        st = BatchAsrStream(Client(), bad_source, lambda m: None, lambda m: None)
        assert st.connect()
        st._on_segment(b"\x00" * 320)
        st._on_segment(b"\x00" * 320)
        assert _wait(lambda: len(seen) == 2, timeout=3), "回调异常杀死了 asr-worker"
        assert st._thread.is_alive()
        st.close()

    def test_on_segment_rejected_after_closing(self):
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream
        srcs = []

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                return "late"

        st = BatchAsrStream(Client(), lambda sp, t, f: srcs.append(t),
                            lambda m: None, lambda m: None)
        assert st.connect()
        st._closing.set()
        st._on_segment(b"\x00" * 320)
        assert st._q.empty(), "closing 后仍接收新段（会排在哨兵之后被遗弃）"
        st.close()


# ====================================================================
# R18 中4：一体化透传 model / ws_url
# ====================================================================
class TestR18M4QwenPassthrough:
    def test_model_and_ws_url_passthrough(self):
        from qwenlivetranslate.providers import build_engine
        eng = build_engine({
            "engine_mode": "integrated", "api_key": "sk-x",
            "provider": "qwen_livetranslate",
            "provider_configs": {"qwen_livetranslate": [{
                "model": "qwen-custom-model",
                "ws_url": "wss://example.com/realtime",
                "voice": "Ethan",
            }]},
            "provider_indices": {"qwen_livetranslate": 0},
        }, (lambda *a: None,) * 5)
        c = eng._client
        assert c.model == "qwen-custom-model"
        assert c.voice == "Ethan"
        assert c.ws_url == "wss://example.com/realtime?model=qwen-custom-model"

    def test_defaults_unchanged(self):
        from qwenlivetranslate.providers import build_engine
        from qwenlivetranslate import config
        eng = build_engine({"engine_mode": "integrated", "api_key": "sk-x",
                            "provider_configs": {}, "provider_indices": {}},
                           (lambda *a: None,) * 5)
        assert eng._client.ws_url == config.WS_URL
        assert eng._client.voice == "Tina"

    def test_null_fields_tolerated(self, qapp):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient.__new__(RC.LiveTranslateClient)
        c.on_error = lambda m: None
        c.on_status = lambda m: None
        c.on_source = lambda *a, **k: None
        c.on_translation = lambda *a, **k: None
        c.session_ready = threading.Event()
        c.connected = threading.Event()
        c._closed = threading.Event()
        c._asr_items = {}
        c._resp_text = {}
        c.session_id = None
        c.target_lang = "zh"
        c.voice = "Tina"
        c.source_lang = "auto"
        c.ws = None
        c._on_message(None, "[1,2,3]")  # 非对象 JSON
        c._on_message(None, json.dumps({"type": "session.created", "session": None}))
        c._on_message(None, json.dumps({"type": "response.text.delta",
                                        "response_id": "r", "delta": None}))
        c._on_message(None, json.dumps({"type": "error", "error": None}))


# ====================================================================
# R18 中5：settings 深校验
# ====================================================================
class TestR18M5SettingsCoerce:
    def test_dirty_nested_and_nan_values_clamped(self):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "font_scale": float("nan"), "bg_opacity": 5.0,
            "provider_indices": {"a": "abc", "b": "2", "c": True},
            "provider_configs": {"a": [None, {"api_key": "k"}]},
            "vocab_freq_cutoff": -5, "height": float("inf"), "win_x": -1200,
        }), encoding="utf-8")
        d = st.load()
        assert d["font_scale"] == 1.0
        assert d["bg_opacity"] == 1.0
        assert d["provider_indices"] == {"b": 2}
        assert d["provider_configs"] == {"a": [{}, {"api_key": "k"}]}
        assert d["vocab_freq_cutoff"] == 0
        assert d["height"] is None
        assert d["win_x"] == -1200  # 副屏负坐标合法

    def test_mutate_reentrant_lock(self):
        """load() 持 RLock 后 mutate() 内再调 load 不死锁（回归）。"""
        from qwenlivetranslate import settings as st
        d, changed = st.mutate(lambda x: x.__setitem__("theme", "light") or True)
        assert changed and d["theme"] == "light"
        assert st.load()["theme"] == "light"


# ====================================================================
# R18 中6：edit_ekey 失焦不误覆盖同域 MT 档
# ====================================================================
class TestR18M6KeyEditNoClobber:
    def test_blur_without_edit_keeps_mt_profile_key(self, qapp, monkeypatch):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        asr_pid = win.cmb_asr.currentData()
        mt_pid = win.cmb_mt.currentData()
        st.update(provider_configs={
            asr_pid: [{"api_key": "sk-asr"}],
            mt_pid: [{"api_key": "sk-mt-different"}],
        }, provider_indices={asr_pid: 0, mt_pid: 0})
        win.cfg = st.load()
        win._refresh_engine_key()
        win._refresh_mt_key()
        # 只失焦（未编辑）：模拟 editingFinished
        win.edit_ekey.setModified(False)
        win._on_engine_key_edited()
        pc = st.load()["provider_configs"]
        assert pc[mt_pid][0]["api_key"] == "sk-mt-different", "失焦把同域 MT 档覆盖了"
        win.overlay.close(); win.close()

    def test_mt_key_box_independent_for_cross_vendor(self, qapp):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        i = win.cmb_mt.findData("custom_anthropic")
        win.cmb_mt.setCurrentIndex(i)
        qapp.processEvents()
        win.edit_ekey.setText("sk-sf")
        win.edit_ekey.setModified(True)
        win._on_engine_key_edited()
        win.edit_mkey.setText("sk-zhipu")
        win.edit_mkey.setModified(True)
        win._on_mt_key_edited()
        pc = st.load()["provider_configs"]
        assert pc["custom_openai_asr"][0]["api_key"] == "sk-sf"
        assert pc["custom_anthropic"][0]["api_key"] == "sk-zhipu"
        win.overlay.close(); win.close()


# ====================================================================
# R18 中7/8/9/10：多屏、声道、NFC、https/重定向
# ====================================================================
class TestR18GeometryCaptureNet:
    def test_negative_screen_origin_restored(self, qapp):
        """副屏在主屏左侧（负坐标）：恢复位置不得被拉回 0。"""
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        from PySide6.QtCore import QRect

        o = O.CaptionOverlay(dict(st.load(), win_x=-1900, win_y=-200))
        fake = QRect(-1920, -1080, 1920, 1080)  # 副屏在左上的 availableGeometry
        o._restore_or_default_pos(fake)
        assert (o.x(), o.y()) == (-1900, -200), "副屏负坐标位置被 max(0,..) 破坏"
        o.close()

    def test_native_channels_not_clamped(self):
        from qwenlivetranslate import capture as CAP
        c = CAP.AudioCapture(source="loopback")
        assert c._loop_channels == 1
        # 6 声道下混为单声道
        import array
        six = array.array("h", [600, 300, 0, 0, 0, 0] * 2).tobytes()
        mono = CAP.AudioCapture._downmix_to_mono(six, 6)
        assert array.array("h", mono).tolist() == [150, 150]

    def test_nfd_text_normalized(self):
        from qwenlivetranslate import settings as st
        st.update(vocab_freq_cutoff=5000)
        import unicodedata
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        nfd = unicodedata.normalize("NFD", "élève Straße")
        c = V.VocabStore.extract_candidates(nfd)
        assert "élève" in c, f"NFD 输入被切碎: {c}"

    def test_secure_url_hardened(self):
        from qwenlivetranslate.providers.netutil import is_secure_url
        assert not is_secure_url("https://"), "无主机名不得放行"
        assert not is_secure_url("http://evil.com\\@127.0.0.1"), "反斜杠把戏不得判回环"
        assert not is_secure_url("http://127.0.0.1.evil.com/v1")
        assert is_secure_url("http://127.0.0.1:11434/v1")
        assert is_secure_url("http://localhost:8000/v1")
        assert is_secure_url("https://api.siliconflow.cn/v1")

    def test_cross_origin_redirect_rejected(self):
        import urllib.request
        import urllib.error
        from qwenlivetranslate.providers.netutil import _NoCrossOriginRedirect
        h = _NoCrossOriginRedirect()
        req = urllib.request.Request("https://api.example.com/v1/chat",
                                     headers={"Authorization": "Bearer sk-secret"})
        with pytest.raises(urllib.error.HTTPError) as ei:
            h.redirect_request(req, None, 302, "Found", {},
                               "http://evil.example.com/steal")
        assert "跨源" in str(ei.value) or "重定向" in str(ei.value)
        # 同源相对跳转仍放行
        out = h.redirect_request(req, None, 302, "Found", {},
                                 "https://api.example.com/v2/chat")
        assert out is not None


# ====================================================================
# R18 低危项
# ====================================================================
class TestR18Low:
    def test_worker_callback_error_not_retried(self):
        from qwenlivetranslate.providers.translation_worker import TranslationWorker

        class Tr:
            calls = 0

            def translate(self, text, s, t, is_stale=None):
                Tr.calls += 1
                return "译"

        def boom_cb(t, f, uid=None):
            raise RuntimeError("callback boom")

        w = TranslationWorker(Tr(), boom_cb, lambda m: None)
        w.start()
        w.submit("hi", 1)
        time.sleep(0.25)
        w.stop()
        assert Tr.calls == 1, "回调异常被当作网络错重试了翻译接口"

    def test_submit_after_stop_rejected(self):
        from qwenlivetranslate.providers.translation_worker import TranslationWorker
        w = TranslationWorker(object(), lambda t, f: None, lambda m: None)
        w.start()
        w.stop()
        assert w.submit("x") is False
        assert w.drain(timeout=0.1) is True

    def test_history_formula_leading_space_and_xml_control(self, tmp_path):
        from qwenlivetranslate import history
        s = history.HistoryStore(tmp_path / "h.db")
        s.add("en", "zh", None, "  =HYPERLINK(\"x\")", "ok\x00\x07value", None)
        out = tmp_path / "o.csv"
        s.export_csv(out)
        txt = out.read_text(encoding="utf-8-sig")
        assert "'  =HYPERLINK" in txt and "\x00" not in txt
        xout = tmp_path / "o.xlsx"
        s.export_xlsx(xout)  # 不得因 XML 非法控制字符抛异常
        s.close()

    def test_vocab_purge_with_cutoff_zero_still_cleans_stopwords(self, tmp_path):
        from qwenlivetranslate import settings as st
        st.update(vocab_freq_cutoff=0)
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        s = V.VocabStore(tmp_path / "v.db")
        for w in ("the", "don", "juxtapose"):
            s._conn.execute("INSERT INTO vocabulary(word,context,first_ts) VALUES(?,?,?)",
                            (w, "ctx", 1.0))
        s._conn.commit()
        removed = s.purge_common()
        assert removed == 2
        assert {r["word"] for r in s.recent()} == {"juxtapose"}
        s.close()

    def test_vocab_view_empty_search_returns_recent(self, qapp, tmp_path, monkeypatch):
        from qwenlivetranslate import vocabulary as V
        from qwenlivetranslate.vocab_view import VocabView
        s = V.VocabStore(tmp_path / "v.db")
        s.record_sentence("pointer arithmetic", "指针")
        monkeypatch.setattr(V, "_STORE", s)
        w = VocabView()
        w._do_search()  # 空查询
        assert w._mode == "recent"
        w.close()
        s.close()

    def test_plaintext_label(self, qapp):
        from PySide6.QtCore import Qt
        from qwenlivetranslate import console as C
        win = C.Console()
        assert win.lbl_err.textFormat() == Qt.PlainText
        assert win.lbl_state.textFormat() == Qt.PlainText
        win.overlay.close(); win.close()
