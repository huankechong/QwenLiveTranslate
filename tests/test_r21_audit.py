# -*- coding: utf-8 -*-
"""R21：第五轮独立审计（Gemini gemini-4-neon-xhigh）5 高 / 8 中 / 低危修复回归。

重点：握手可取消（_connect_done + _connecting_client）、DEFAULTS 深拷贝、
AB-BA 锁序、状态机原子化（_atomic_start）、ST_RECONNECTING、淡出三连。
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
# R21-H1：握手可取消
# ====================================================================
class TestR21H1CancellableHandshake:
    def test_stop_interrupts_slow_connect(self, fakes, monkeypatch):
        """慢握手期间 stop 必须立即返回（旧版干等 connect 15s）。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient

        class SlowConnect(FakeClient):
            def connect(self, timeout=15):
                self._done = getattr(self, "_done", threading.Event())
                self._done.wait(timeout)
                return False

            def close(self):
                self._done = getattr(self, "_done", threading.Event())
                self._done.set()
                super().close()

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: SlowConnect(*cb[:4], on_disconnect=cb[4]))
        c = CTRL.SessionController(on_event=lambda k, p: None)
        t1 = threading.Thread(target=c.start, daemon=True)
        t1.start()
        assert _wait(lambda: c._connecting_client is not None)
        t0 = time.time()
        c.stop()
        assert time.time() - t0 < 1.5, "stop 未中断在途握手"
        t1.join(timeout=3)
        assert c.state == CTRL.ST_IDLE

    def test_client_connect_done_woken_by_close(self):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient("zh", lambda *a: None, lambda *a: None,
                                   lambda m: None, lambda m: None, api_key="sk-x")
        assert not c._connect_done.is_set()
        c.close()
        assert c._connect_done.is_set(), "close 未唤醒 connect 等待者"

    def test_ws_close_wakes_connect_waiter(self):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient("zh", lambda *a: None, lambda *a: None,
                                   lambda m: None, lambda m: None, api_key="sk-x")
        c._on_ws_close(None, 1006, "auth fail")
        assert c._connect_done.is_set()
        assert c._ws_failed

    def test_ws_error_not_overwritten_by_timeout_text(self):
        from qwenlivetranslate import realtime_client as RC
        errs = []
        c = RC.LiveTranslateClient("zh", lambda *a: None, lambda *a: None,
                                   lambda m: None, errs.append, api_key="sk-x")
        c._on_ws_error(None, "401 Unauthorized")
        assert any("401" in e for e in errs)
        # connect 的超时分支不得再覆盖（_ws_failed 已置）
        assert c._ws_failed


# ====================================================================
# R21-H2：DEFAULTS 深拷贝
# ====================================================================
class TestR21H2DeepDefaults:
    def test_load_does_not_share_nested_dicts(self):
        from qwenlivetranslate import settings as st
        d = st.load()
        assert d["provider_configs"] is not st.DEFAULTS["provider_configs"]
        assert d["provider_indices"] is not st.DEFAULTS["provider_indices"]

    def test_mutate_does_not_leak_into_fresh_load(self):
        from qwenlivetranslate import settings as st
        from pathlib import Path
        import tempfile
        st.mutate(lambda data: data["provider_configs"].__setitem__(
            "leak_pid", [{"api_key": "sk-leak"}]) or True)
        st.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "nonexistent.json"
        assert st.load()["provider_configs"] == {}
        assert "leak_pid" not in st.DEFAULTS["provider_configs"]


# ====================================================================
# R21-H3：AB-BA 锁序
# ====================================================================
class TestR21H3LockOrder:
    def test_concurrent_record_and_update_no_deadlock(self, tmp_path):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        s = V.VocabStore(tmp_path / "v.db")
        done = []

        def bg():
            for i in range(30):
                s.record_sentence(f"juxtapose{i} archetypes", "译")
            done.append(1)

        t = threading.Thread(target=bg, daemon=True)
        t.start()
        for i in range(30):
            st.update(vocab_freq_cutoff=5000 if i % 2 else 4000)
        t.join(timeout=10)
        assert done, "AB-BA 死锁"
        s.close()

    def test_freq_cutoff_loads_outside_freq_lock(self):
        import ast
        import inspect
        import textwrap
        from qwenlivetranslate import vocabulary as V
        src = textwrap.dedent(inspect.getsource(V._freq_cutoff))
        tree = ast.parse(src)
        # AST 级检查：任何 with _FREQ_LOCK 块内不得有 st.load 调用
        for node in ast.walk(tree):
            if isinstance(node, ast.With):
                is_freq = any(
                    isinstance(it.context_expr, ast.Name)
                    and it.context_expr.id == "_FREQ_LOCK"
                    for it in node.items)
                if is_freq:
                    for sub in ast.walk(node):
                        if (isinstance(sub, ast.Call)
                                and isinstance(sub.func, ast.Attribute)
                                and sub.func.attr == "load"):
                            pytest.fail("st.load 仍在 _FREQ_LOCK 临界区内")


# ====================================================================
# R21-H4/H5：状态机原子化
# ====================================================================
class TestR21H4H5Atomic:
    def test_connect_cancel_cleanup_outside_lock(self, fakes, monkeypatch):
        """_connect 取消分支的 close/stop 不得持 _lock（源码级 + 行为级）。"""
        import inspect
        from qwenlivetranslate import controller as CTRL
        src = inspect.getsource(CTRL.SessionController._connect)
        i = src.index("cancelled = (")
        seg = src[i:i+500]
        # cancelled 赋值后先退出 with 块再 close
        assert "if cancelled:" in seg
        close_part = seg.split("if cancelled:")[1]
        assert "with self._lock" not in close_part.split("ok = client.connect")[0]

    def test_restart_during_connecting_waits_and_revives(self, fakes, monkeypatch):
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient, FakeCapture

        class ConnectOnce:
            n = 0

            def __init__(self, *a, **k):
                from qwenlivetranslate.providers.base import AudioSpec
                self.audio_spec = AudioSpec(16000)
                self.session_ready = threading.Event()
                self.session_ready.set()
                self.connected = threading.Event()
                self.connected.set()
                self.on_error = lambda m: None
                self.source = "mic"
                self._done = threading.Event()

            def connect(self, timeout=15):
                ConnectOnce.n += 1
                if ConnectOnce.n == 1:
                    self._done.wait(timeout)
                    return False
                return True

            def close(self):
                self._done.set()

            def push_audio(self, pcm):
                pass

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: ConnectOnce(*cb[:4], on_disconnect=cb[4]))
        monkeypatch.setattr(CTRL, "AudioCapture", FakeCapture)
        c = CTRL.SessionController(on_event=lambda k, p: None)
        t1 = threading.Thread(target=c.start, daemon=True)
        t1.start()
        assert _wait(lambda: c.state == CTRL.ST_CONNECTING)
        time.sleep(0.1)
        c.restart()
        t1.join(timeout=5)
        assert _wait(lambda: c.state == CTRL.ST_RUNNING, timeout=6), c.state
        c.stop()

    def test_stop_during_restart_no_revival(self, fakes, monkeypatch):
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient

        class SlowClose(FakeClient):
            def close(self):
                time.sleep(0.3)
                super().close()

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: SlowClose(*cb[:4], on_disconnect=cb[4]))
        c = CTRL.SessionController(on_event=lambda k, p: None)
        assert c.start()
        t1 = threading.Thread(target=c.restart, daemon=True)
        t1.start()
        assert _wait(lambda: c.state == CTRL.ST_STOPPING)
        c.stop()
        t1.join(timeout=5)
        time.sleep(0.5)
        assert c.state == CTRL.ST_IDLE and c._client is None

    def test_atomic_start_rejects_stale_token(self, fakes):
        from qwenlivetranslate import controller as CTRL
        c = CTRL.SessionController(on_event=lambda k, p: None)
        stale = c._start_token
        c._start_token += 1   # 模拟用户操作推进
        assert c._atomic_start(token_hint=stale) is False
        assert c.state == CTRL.ST_IDLE


# ====================================================================
# R21-M2：ST_RECONNECTING
# ====================================================================
class TestR21M2Reconnecting:
    def test_disconnect_enters_reconnecting_and_cancel(self, fakes, monkeypatch):
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient

        class FailAfterFirst(FakeClient):
            n = 0

            def connect(self, timeout=15):
                FailAfterFirst.n += 1
                return FailAfterFirst.n <= 1

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: FailAfterFirst(*cb[:4], on_disconnect=cb[4]))
        monkeypatch.setattr(CTRL.SessionController, "RECONNECT_BACKOFF",
                            (0.3, 0.5, 0.7))
        c = CTRL.SessionController(on_event=lambda k, p: None)
        assert c.start()
        c._on_unexpected_disconnect(1006, "x")
        assert _wait(lambda: c.state == CTRL.ST_RECONNECTING, timeout=3)
        c.stop()
        assert _wait(lambda: c.state == CTRL.ST_IDLE, timeout=3)
        time.sleep(1.0)
        assert c.state == CTRL.ST_IDLE, "取消重连后复活"

    def test_console_maps_reconnecting_to_cancel_button(self, qapp):
        from qwenlivetranslate import console as C
        from qwenlivetranslate.controller import ST_RECONNECTING
        win = C.Console()
        win.timer.stop()
        win._on_state(ST_RECONNECTING)
        assert win.btn_start.text() == "取消重连"
        assert win.btn_start.isEnabled()
        win.overlay.close(); win.close()


# ====================================================================
# R21-M1：淡出三连
# ====================================================================
class TestR21M1FadeTriple:
    def test_drain_does_not_flip_button_during_fade(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        win.overlay.setWindowOpacity(1.0)
        win._apply_caption_visibility(False)
        time.sleep(0.03)
        win.timer.start(80)
        deadline = time.time() + 0.09
        while time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert not win.btn_caption.isChecked(), "_drain 把按钮拨回选中"
        win.timer.stop()
        win.close()
        qapp.processEvents()

    def test_hotkey_revokes_during_fade(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        win.overlay.setWindowOpacity(1.0)
        win._apply_caption_visibility(False)
        time.sleep(0.03)
        win._toggle_caption_visible()   # 热键路径
        deadline = time.time() + 0.5
        while time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert win.overlay.isVisible(), "热键淡出撤回失效"
        win.close()
        qapp.processEvents()

    def test_is_fading_out_resets_after_finish(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        win.overlay.setWindowOpacity(1.0)
        win._apply_caption_visibility(False)
        deadline = time.time() + 0.5
        while time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert not win.overlay.isVisible()
        assert not win.overlay.is_fading_out, "淡出结束标志未复位"
        win.close()
        qapp.processEvents()


# ====================================================================
# R21-M3~M7
# ====================================================================
class TestR21M3toM7:
    def test_asr_empty_result_drops_t0(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        rows = []

        class MemHist:
            def add(self, **kw):
                rows.append(kw)
                return len(rows)
        win._hist_store = MemHist()
        win._enqueue("status", C.SPEECH_STOPPED_MARK); win._drain()
        time.sleep(0.1)
        win._enqueue("status", C.SEGMENT_DROPPED_MARK); win._drain()
        win._enqueue("status", C.SPEECH_STOPPED_MARK); win._drain()
        time.sleep(0.03)
        win._enqueue("source", (None, "two", True, 2)); win._drain()
        win._enqueue("translation", ("二", True, 2)); win._drain()
        assert len(rows) == 1 and rows[0]["latency_ms"] < 120
        win.overlay.close(); win.close()

    def test_pipeline_mt_key_precheck(self):
        from qwenlivetranslate.providers.pipeline import SeparatedPipeline
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        from qwenlivetranslate.providers.base import AudioSpec

        class FakeAsr:
            provider_id = "a"
            display_name = "FA"
            audio_spec = AudioSpec(16000)

            def __init__(self):
                self.connected = threading.Event()
                self.session_ready = threading.Event()
                self.on_source = None

            def connect(self, timeout=15):
                self.connected.set()
                self.session_ready.set()
                return True

            def push_audio(self, p):
                pass

            def close(self):
                pass

        errs = []
        pipe = SeparatedPipeline(
            FakeAsr(),
            OpenAICompatTranslator("", "m", base_url="https://api.example.com/v1"),
            (lambda *a: None, lambda *a: None, lambda m: None,
             errs.append, lambda *a: None))
        assert not pipe.connect()
        assert errs and "翻译" in errs[0]

    def test_same_vendor_empty_asr_clears_mt(self, monkeypatch):
        """P4 改写：同端点下 ASR key 为空不再清空 MT 独立 key，反之亦然。"""
        for env in ("SILICONFLOW_API_KEY", "ZHIPU_API_KEY"):
            monkeypatch.delenv(env, raising=False)
        from qwenlivetranslate import settings as st
        from qwenlivetranslate.providers import _resolve
        st.update(engine_mode="separated", provider_configs={
            "custom_openai_asr": [{"base_url": "https://api.openai.com/v1", "api_key": ""}],
            "custom_openai": [{"base_url": "https://api.openai.com/v1", "api_key": "sk-mt"}]},
            asr_provider="custom_openai_asr", mt_provider="custom_openai")
        cfg = st.load()
        assert _resolve(cfg, "custom_openai")["api_key"] == "sk-mt"
        assert _resolve(cfg, "custom_openai_asr")["api_key"] == ""

    def test_profile_key_stripped(self, qapp):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        st.update(provider_configs={"qwen_livetranslate": [{"api_key": "   "}]})
        win = C.Console()
        assert win._profile_key("qwen_livetranslate") == ""
        win.overlay.close(); win.close()

    def test_integrated_key_status_env_priority(self, qapp, monkeypatch):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
        st.update(engine_mode="integrated", api_key="sk-top", provider_configs={})
        win = C.Console()
        ok, text = win._key_status()
        assert ok and "环境变量" in text, text
        win.overlay.close(); win.close()

    def test_mixed_cjk_extraction(self):
        from qwenlivetranslate import settings as st
        st.update(vocab_freq_cutoff=0)
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        c = V.VocabStore.extract_candidates("这个API很好用，用Python写代码")
        assert "api" in c and "python" in c
        assert not any("这个" in w or "写代码" in w for w in c)
        st.update(vocab_freq_cutoff=5000)

    def test_search_casefold_non_ascii(self, tmp_path):
        from qwenlivetranslate import vocabulary as V
        s = V.VocabStore(tmp_path / "v.db")
        s._conn.execute("INSERT INTO vocabulary(word,context,first_ts) VALUES(?,?,?)",
                        ("élève", "ctx", 1.0))
        s._conn.commit()
        assert len(s.search("Élève")) == 1
        s.close()

    def test_restart_if_running_idle_early_return(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        win.ctrl.state = "idle"
        win._restart_gate_ms = float("-inf")
        win._restart_if_running()
        win._restart_if_running()
        assert not win._restart_pending, "IDLE 态挂了延迟重启定时器"
        assert win._restart_gate_ms == float("-inf"), "IDLE 态消耗了节流门"
        win.overlay.close(); win.close()


# ====================================================================
# R21 低危
# ====================================================================
class TestR21Low:
    def test_response_id_null_cleaned(self):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient.__new__(RC.LiveTranslateClient)
        c.on_translation = lambda *a, **k: None
        c.on_status = lambda m: None
        c.on_error = lambda m: None
        c._closed = threading.Event()
        c._asr_items = {}
        c._resp_text = {}
        c.session_ready = threading.Event()
        c.connected = threading.Event()
        c.session_id = None
        c._on_message(None, json.dumps({"type": "response.text.delta",
                                        "response_id": None, "delta": "hi"}))
        c._on_message(None, json.dumps({"type": "response.cancelled",
                                        "response_id": None}))
        assert c._resp_text == {}, c._resp_text

    def test_same_host_different_port_not_same_vendor(self):
        """P4 改写：同域 key 跟随工具函数（_same_host/_apply_same_vendor_key）已彻底移除。"""
        from qwenlivetranslate import providers as P
        assert not hasattr(P, "_same_host")
        assert not hasattr(P, "_apply_same_vendor_key")

    def test_translate_skips_stale(self):
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        t = OpenAICompatTranslator("sk-x", "m")
        assert t.translate("hi", "en", "zh", is_stale=lambda: True) == ""

    def test_history_csv_none_ts(self, tmp_path):
        from qwenlivetranslate import history
        s = history.HistoryStore(tmp_path / "h.db")
        s._conn.execute("INSERT INTO history(ts,source_lang,target_lang,original,translation)"
                        " VALUES(NULL,'en','zh','a','b')")
        s._conn.commit()
        out = tmp_path / "o.csv"
        n = s.export_csv(out)   # 不得因 ts=None 抛异常
        assert n == 1
        s.close()

    def test_update_coerces_values(self):
        from qwenlivetranslate import settings as st
        st.update(font_scale="abc", width=99999)
        d = st.load()
        assert d["font_scale"] == 1.0
        assert d["width"] == 1600
