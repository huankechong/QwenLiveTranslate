# -*- coding: utf-8 -*-
"""R20：第四轮独立审计（Gemini gemini-4-neon-high）3 高 / 10 中 / 低危修复回归。

重点：**用户操作序列级**断言（关开窗口、快速启停、淡出撤回、同域切换），
以及重做后的收尾状态机（引用计数 + Condition）的并发路径。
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
# R20-H1：生词窗关闭后可反复重开（WA_DeleteOnClose + destroyed 清引用）
# ====================================================================
class TestR20H1VocabReopen:
    def test_close_and_reopen_three_times(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        for _ in range(3):
            win._open_vocab()
            qapp.processEvents()
            assert win._vocab_win is not None and win._vocab_win.isVisible()
            win._vocab_win.close()
            qapp.processEvents()
            assert win._vocab_win is None, "destroyed 未清引用"
        win._open_vocab()
        qapp.processEvents()
        assert win._vocab_win.isVisible()
        assert "打开失败" not in win.lbl_err.text()
        win.close()
        qapp.processEvents()


# ====================================================================
# R20-H2：收尾状态机（引用计数 + Condition）
# ====================================================================
class TestR20H2TeardownMachine:
    def test_cancelled_start_does_not_open_capture(self, fakes, monkeypatch):
        """stop 收尾中 → start（等待）→ stop 取消：被取消的 start 不得开采集器。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient, FakeCapture

        class SlowClose(FakeClient):
            def close(self):
                time.sleep(0.3)
                super().close()

        caps = []

        class CountCap(FakeCapture):
            def start(self):
                caps.append(1)

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: SlowClose(*cb[:4], on_disconnect=cb[4]))
        monkeypatch.setattr(CTRL, "AudioCapture", CountCap)
        c = CTRL.SessionController(on_event=lambda k, p: None)
        assert c.start()
        t1 = threading.Thread(target=c.stop, daemon=True)
        t1.start()
        assert _wait(lambda: c.state == CTRL.ST_STOPPING)
        t2 = threading.Thread(target=c.start, daemon=True)
        t2.start()
        assert _wait(lambda: c.state == CTRL.ST_CONNECTING)
        c.stop()                      # 取消等待中的 T2
        t1.join(timeout=5)
        t2.join(timeout=5)
        time.sleep(0.2)
        assert len(caps) == 1, f"被取消的 start 仍开了采集器: {len(caps)}"
        assert c.state == CTRL.ST_IDLE
        assert c._teardown_active == 0

    def test_disconnect_cleanup_marks_stopping(self, fakes, monkeypatch):
        """断线清理期状态必须是 STOPPING（旧版保持 RUNNING，stop 误判无收尾）。"""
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
        c._on_unexpected_disconnect(1006, "x")
        assert c.state == CTRL.ST_STOPPING
        assert c._teardown_active >= 1
        c.stop()                      # 清理期用户停止：不得提前解除收尾
        assert _wait(lambda: c.state == CTRL.ST_IDLE and c._teardown_active == 0,
                     timeout=6)

    def test_restart_wait_timeout_lands_error(self, fakes, monkeypatch):
        """restart-wait 超时必须显式落 ERROR（旧版静默卡死 STOPPING）。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient

        class HangClose(FakeClient):
            def close(self):
                time.sleep(2.0)

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: HangClose(*cb[:4], on_disconnect=cb[4]))
        c = CTRL.SessionController(on_event=lambda k, p: None)
        c.teardown_wait_s = 0.3       # 实例级调小等待上限
        assert c.start()
        t1 = threading.Thread(target=c.restart, daemon=True)
        t1.start()
        assert _wait(lambda: c.state == CTRL.ST_STOPPING)
        t2 = threading.Thread(target=c.restart, daemon=True)
        t2.start()
        assert _wait(lambda: c.state == CTRL.ST_ERROR, timeout=3), c.state
        t1.join(timeout=5)
        t2.join(timeout=2)
        # ERROR 态可手动恢复
        c.teardown_wait_s = 10
        assert c.start()
        c.stop()

    def test_double_restart_revives(self, fakes, monkeypatch):
        """STOPPING 中再 restart：收尾完成后正常复活（不卡死）。"""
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
        t2 = threading.Thread(target=c.restart, daemon=True)
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert _wait(lambda: c.state == CTRL.ST_RUNNING, timeout=5), c.state
        c.stop()

    def test_connect_private_capture_protected(self, fakes, monkeypatch):
        """连接期 stop→start：新 start 必须等旧 _connect 私有 capture 释放。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient, FakeCapture

        class SlowConnect(FakeClient):
            def connect(self, timeout=15):
                time.sleep(0.4)
                return True

            def close(self):
                time.sleep(0.15)
                super().close()

        order = []

        class OrderCap(FakeCapture):
            def start(self):
                order.append("start")

            def stop(self):
                order.append("stop")

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: SlowConnect(*cb[:4], on_disconnect=cb[4]))
        monkeypatch.setattr(CTRL, "AudioCapture", OrderCap)
        c = CTRL.SessionController(on_event=lambda k, p: None)
        t1 = threading.Thread(target=c.start, daemon=True)
        t1.start()
        time.sleep(0.15)              # T1 在 connect（私有 capture 已开）
        c.stop()
        t2 = threading.Thread(target=c.start, daemon=True)
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        time.sleep(0.2)
        assert order.count("start") == 2 and "stop" in order
        assert order.index("stop") < len(order) - 1, f"新采集器抢跑: {order}"
        c.stop()

    def test_teardown_wait_covers_separated_close(self):
        """等待上限必须 ≥ 分离式 close 真实上限（R20-H2 超时倒挂）。"""
        from qwenlivetranslate import controller as CTRL
        from qwenlivetranslate.providers.asr import http_batch as HB
        from qwenlivetranslate.providers.translation_worker import TranslationWorker
        worst = HB._DRAIN_TAIL_S + 2.0 + 6.0 + 3.0   # ASR 阶段1+2 + drain + stop
        assert CTRL.TEARDOWN_WAIT_S >= worst


# ====================================================================
# R20-H3（P4 改写）：识别/翻译 Key 彻底独立，不自动跟随、不互写
# ====================================================================
class TestR20H3SameVendorKey:
    def _clean_env(self, monkeypatch):
        for env in ("SILICONFLOW_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY"):
            monkeypatch.delenv(env, raising=False)

    def test_switch_to_same_vendor_mt_gets_asr_key(self, qapp, monkeypatch):
        self._clean_env(monkeypatch)
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        from qwenlivetranslate.providers import build_engine
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        win.edit_ekey.setText("sk-asr")
        win.edit_ekey.setModified(True)
        win._on_engine_key_edited()
        i = win.cmb_mt.findData("custom_gemini")
        win.cmb_mt.setCurrentIndex(i)
        qapp.processEvents()
        eng = build_engine(st.load(), (lambda *a: None,) * 5)
        assert eng._asr._client.api_key == "sk-asr"
        assert eng._worker.translator.api_key == ""
        win.overlay.close(); win.close()

    def test_stale_mt_key_follows_new_asr_key(self, qapp, monkeypatch):
        self._clean_env(monkeypatch)
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        from qwenlivetranslate.providers import build_engine
        st.update(engine_mode="separated",
                  asr_provider="custom_openai_asr", mt_provider="custom_openai",
                  provider_configs={
                      "custom_openai_asr": [{"base_url": "https://api.openai.com/v1", "model": "whisper-1", "api_key": "sk-old"}],
                      "custom_openai": [{"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "api_key": "sk-mt"}],
                  })
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.edit_ekey.setText("sk-new")
        win.edit_ekey.setModified(True)
        win._on_engine_key_edited()
        eng = build_engine(st.load(), (lambda *a: None,) * 5)
        assert eng._asr._client.api_key == "sk-new"
        assert eng._worker.translator.api_key == "sk-mt", "改 ASR key 不得覆盖 MT 独立 key"
        win.overlay.close(); win.close()

    def test_cross_vendor_never_falls_back(self, monkeypatch):
        self._clean_env(monkeypatch)
        from qwenlivetranslate import settings as st
        from qwenlivetranslate.providers import build_engine
        st.update(engine_mode="separated", api_key="",
                  provider_configs={"custom_openai_asr": [{"base_url": "https://api.openai.com/v1", "model": "whisper-1", "api_key": "sk-asr"}]},
                  asr_provider="custom_openai_asr", mt_provider="custom_anthropic")
        eng = build_engine(st.load(), (lambda *a: None,) * 5)
        assert eng._worker.translator.api_key == ""

    def test_mt_own_key_survives_empty_asr(self, monkeypatch):
        self._clean_env(monkeypatch)
        from qwenlivetranslate import settings as st
        from qwenlivetranslate.providers import build_engine
        st.update(engine_mode="separated", api_key="",
                  provider_configs={
                      "custom_openai_asr": [{"base_url": "https://api.openai.com/v1", "model": "whisper-1", "api_key": ""}],
                      "custom_openai": [{"base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "api_key": "sk-mt"}]},
                  asr_provider="custom_openai_asr", mt_provider="custom_openai")
        eng = build_engine(st.load(), (lambda *a: None,) * 5)
        assert eng._worker.translator.api_key == "sk-mt"


# ====================================================================
# R20-M1/M3：ASR 尾句与延迟计时
# ====================================================================
class TestR20M1M3Timing:
    def test_drain_tail_set_before_closing(self):
        """close 内置位顺序：drain_tail 必须先于 closing（源码级回归）。"""
        import inspect
        from qwenlivetranslate.providers.asr import http_batch as HB
        src = inspect.getsource(HB.BatchAsrStream.close)
        assert src.index("_drain_tail = True") < src.index("_closing.set()")

    def test_lost_sentence_does_not_shift_latency(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        rows = []

        class MemHist:
            def add(self, **kw):
                rows.append(kw)
                return len(rows)
        win._hist_store = MemHist()
        # 句1 断句+原文，但译文丢失
        win._enqueue("status", C.SPEECH_STOPPED_MARK); win._drain()
        time.sleep(0.1)
        win._enqueue("source", (None, "one", True, 1)); win._drain()
        # 句2 完整
        win._enqueue("status", C.SPEECH_STOPPED_MARK); win._drain()
        time.sleep(0.03)
        win._enqueue("source", (None, "two", True, 2)); win._drain()
        win._enqueue("translation", ("二", True, 2)); win._drain()
        assert len(rows) == 1 and rows[0]["original"] == "two"
        assert rows[0]["latency_ms"] < 120, f"延迟错配句1: {rows[0]['latency_ms']}"
        assert win._speech_t0_queue == []
        win.overlay.close(); win.close()

    def test_speech_stopped_at_enqueue_not_recognize(self):
        """断句状态在入队时发（含排队耗时的口径），不在 worker 出队时。"""
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream
        msgs = []
        gate = threading.Event()

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                gate.wait(2)
                return "x"

        st = BatchAsrStream(Client(), lambda *a: None, msgs.append, lambda m: None)
        assert st.connect()
        st._on_segment(b"\x00" * 320)
        # worker 还卡在 transcribe，但断句状态应已发出
        assert _wait(lambda: "… 静音，翻译中" in msgs, timeout=1), msgs
        gate.set()
        st.close()


# ====================================================================
# R20-M2/M4/M5/M6：console/overlay 交互
# ====================================================================
class TestR20ConsoleInteraction:
    def test_key_light_text_matches_mode(self, qapp, monkeypatch):
        for env in ("SILICONFLOW_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY",
                    "DASHSCOPE_API_KEY"):
            monkeypatch.delenv(env, raising=False)
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        st.update(engine_mode="separated", api_key="sk-dash-only", provider_configs={})
        win = C.Console()
        assert not win._has_any_key()
        assert "缺" in win.lbl_key.text() and "已保存" not in win.lbl_key.text()
        win.overlay.close(); win.close()

    def test_cancel_click_during_start_window(self, qapp, monkeypatch):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        starts, stops = [], []
        gate = threading.Event()
        monkeypatch.setattr(win.ctrl, "start",
                            lambda: (starts.append(1), gate.wait(2), True)[-1])
        monkeypatch.setattr(win.ctrl, "stop", lambda: stops.append(1))
        win._on_start_stop()          # start 在飞，state 仍 IDLE
        win._on_start_stop()          # 点「取消连接」→ 必须发 stop
        time.sleep(0.15)
        assert len(starts) == 1 and len(stops) == 1
        gate.set()
        win.overlay.close(); win.close()

    def test_old_worker_does_not_clear_new_guard(self, qapp, monkeypatch):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        gate1, gate2 = threading.Event(), threading.Event()
        seq = []

        def start1():
            seq.append(1)
            gate1.wait(2)
            return True

        def start2():
            seq.append(2)
            gate2.wait(2)
            return True

        monkeypatch.setattr(win.ctrl, "start", start1)
        win._on_start_stop()          # op#1
        time.sleep(0.05)
        monkeypatch.setattr(win.ctrl, "stop", lambda: None)
        win._on_start_stop()          # 取消（op#2 stop）
        win.ctrl.state = "idle"
        monkeypatch.setattr(win.ctrl, "start", start2)
        win._on_start_stop()          # op#3 start
        pending = win._op_pending
        gate1.set()                   # op#1 旧线程此刻结束
        time.sleep(0.2)
        assert win._op_pending == pending, "旧线程清掉了新操作的守卫"
        gate2.set()
        win.overlay.close(); win.close()

    def test_fade_out_revoke_via_console(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        win.overlay.setWindowOpacity(1.0)
        win._apply_caption_visibility(False)
        time.sleep(0.03)
        assert win.overlay.is_fading_out
        win._apply_caption_visibility(True)   # 淡出前半段撤回
        deadline = time.time() + 0.5
        while time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        assert win.overlay.isVisible(), "淡出撤回被防抖吞掉"
        win.close()
        qapp.processEvents()

    def test_drag_uses_mouse_screen(self, qapp, monkeypatch):
        """拖拽按鼠标位置查屏（源码级 + 行为级：mock screenAt 返回副屏）。"""
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        from PySide6.QtCore import QRect, QPoint, Qt
        from PySide6.QtGui import QGuiApplication

        class FakeScreen:
            def availableGeometry(self):
                return QRect(-1920, 0, 1920, 1080)

        seen = []

        def fake_screen_at(pt):
            seen.append(pt)
            return FakeScreen() if pt.x() < 0 else None

        monkeypatch.setattr(QGuiApplication, "screenAt", staticmethod(fake_screen_at))
        o = O.CaptionOverlay(st.load())
        o.show()
        o._press_pos = QPoint(10, 10)

        class FakeEvent:
            def buttons(self):
                return Qt.LeftButton

            def globalPosition(self):
                from PySide6.QtCore import QPointF
                return QPointF(-1000, 300)   # 鼠标在副屏

        o.mouseMoveEvent(FakeEvent())
        assert seen and seen[-1].x() == -1000
        assert o.x() < 0, f"窗口没跟到副屏: {o.x()}"
        o.close()


# ====================================================================
# R20-M7/M8/M9/L5/L6：输入校验与探活
# ====================================================================
class TestR20Validation:
    def test_non_str_profile_keys_dropped(self, qapp):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "provider_configs": {"custom_openai_asr": [
                {"api_key": 12345, "base_url": True, "model": 7}]},
            "engine_mode": "separated"}), encoding="utf-8")
        d = st.load()
        assert d["provider_configs"]["custom_openai_asr"] == [{}]
        from qwenlivetranslate import console as C
        win = C.Console()             # 不得启动即崩
        win.overlay.close(); win.close()

    def test_ws_url_backslash_and_crlf_rejected(self):
        from qwenlivetranslate.providers.netutil import is_secure_ws_url
        assert not is_secure_ws_url("ws://evil.com\\@127.0.0.1/rt")
        assert not is_secure_ws_url("wss://x.com/\r\nInjected: 1")
        assert is_secure_ws_url("wss://dashscope.aliyuncs.com/x")
        assert is_secure_ws_url("ws://localhost:9000/x")

    def test_mt_test_connection_json_guard(self):
        import io
        from unittest import mock
        from qwenlivetranslate.providers.mt import openai_compat as OC

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        t = OC.OpenAICompatTranslator("sk-x", "m", base_url="https://api.example.com/v1")
        with mock.patch.object(OC, "safe_urlopen", return_value=FakeResp(b"[]")):
            ok, msg = t.test_connection()
            assert not ok
        with mock.patch.object(OC, "safe_urlopen",
                               return_value=FakeResp(b'{"data": null}')):
            ok, msg = t.test_connection()
            assert ok and "0 个模型" in msg

    def test_other_model_param_not_hijacked(self):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient.__new__(RC.LiveTranslateClient)
        c.model = "my-model"
        url = c._compose_ws_url("wss://x.com/rt?other_model=abc")
        assert "other_model=abc" in url and "model=my-model" in url

    def test_bad_prompt_is_permanent(self):
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        from qwenlivetranslate.providers.mt.errors import TranslateError
        t = OpenAICompatTranslator("sk-x", "m", base_url="https://api.example.com/v1",
                                   prompt="translate {foo}")
        with pytest.raises(TranslateError) as ei:
            t.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"


# ====================================================================
# R20-L1/L3/L4/L7：低危
# ====================================================================
class TestR20Low:
    def test_err_color_reset_after_success(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win._set_err("✅ 连接正常", ok=True)
        assert win.tk["ok"] in win.lbl_err.styleSheet()
        win._set_err("⚠️ 运行时报错")
        assert win.tk["bad"] in win.lbl_err.styleSheet()
        win.overlay.close(); win.close()

    def test_whitespace_first_frame_skipped(self, qapp):
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        o = O.CaptionOverlay(st.load())
        o.set_translation("   ")
        assert o.trn_browser.toPlainText().strip() == ""
        o.set_translation("你好")
        assert o.trn_browser.toPlainText().strip() == "你好"
        o.close()

    def test_unicode_sentence_spacing(self, qapp):
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        o = O.CaptionOverlay(st.load())
        o.set_translation("über")
        o.finalize_utterance()
        o.set_translation("alles")
        txt = o.trn_browser.toPlainText()
        assert "über alles" in txt, f"变音字母句间未插空格: {txt!r}"
        o.close()

    def test_history_window_single_refresh(self, qapp, monkeypatch):
        from qwenlivetranslate import history_view
        calls = []
        orig = history_view.HistoryWindow.refresh

        def counting(self):
            calls.append(1)
            return orig(self)

        monkeypatch.setattr(history_view.HistoryWindow, "refresh", counting)
        w = history_view.open_window()
        assert len(calls) == 1, f"启动重复 refresh: {len(calls)}"
        w.close()
