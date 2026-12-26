# -*- coding: utf-8 -*-
"""R19：第三轮独立审计（Gemini gemini-helium-xhigh）3 高 / 9 中 / 低危修复回归。

重点补前两轮测试的盲区：**穿透装配层**的端到端断言（controller 回调
签名、init_ui 真实多屏路径、_resolve 空档语义），不再只测内层函数。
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
# R19 高1：utt_id 必须穿透 SessionController（端到端，不绕过装配层）
# ====================================================================
class TestR19H1UttIdEndToEnd:
    def test_wire_callbacks_accept_utt_id(self):
        from qwenlivetranslate.providers.sigutil import accepts_positional
        from qwenlivetranslate import controller as CTRL
        cb = CTRL.SessionController(on_event=lambda k, p: None)._wire_callbacks()
        assert accepts_positional(cb[0], 4), "on_source 签名缺 utt_id"
        assert accepts_positional(cb[1], 3), "on_translation 签名缺 utt_id"

    def test_separated_pipeline_through_controller_pairs_by_id(self, qapp, monkeypatch):
        """真实链路：SeparatedPipeline → controller._wire_callbacks →
        console._drain → history 配对。MT 丢第一句后第二句不得错配。"""
        from qwenlivetranslate import console as C
        from qwenlivetranslate import controller as CTRL
        from qwenlivetranslate.providers.base import AudioSpec
        from qwenlivetranslate.providers.pipeline import SeparatedPipeline

        events = []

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

            def push_audio(self, pcm):
                pass

            def close(self):
                pass

        class DropFirstMt:
            model = "FM"

            def __init__(self):
                self.n = 0

            def translate(self, text, s, t, is_stale=None):
                self.n += 1
                if self.n == 1:
                    return ""          # 第一句译文丢弃（模拟过期/失败）
                return f"译:{text}"

        win = C.Console()
        win.timer.stop()
        win._hist_store = _MemHist()
        # 用真实 controller 的回调包装（不直接 _enqueue 塞元组）
        ctrl = CTRL.SessionController(on_event=win._enqueue)
        callbacks = ctrl._wire_callbacks()
        fa = FakeAsr()
        pipe = SeparatedPipeline(fa, DropFirstMt(), callbacks)
        assert pipe.connect()
        fa.on_source(None, "first sentence", True)
        fa.on_source(None, "second sentence", True)
        assert _wait(lambda: len([e for e in win.events.queue if e[0] == "translation"]) >= 1,
                     timeout=3)
        pipe.close()
        win._drain()
        rows = win._hist_store.rows
        assert len(rows) == 1
        assert rows[0]["original"] == "second sentence", \
            f"utt_id 未穿透 controller，FIFO 错配: {rows}"
        win.overlay.close(); win.close()


class _MemHist:
    def __init__(self):
        self.rows = []

    def add(self, **kw):
        self.rows.append(kw)
        return len(self.rows)


# ====================================================================
# R19 高2：_resolve 空 provider_configs 语义 + env 优先
# ====================================================================
class TestR19H2ResolveEmpty:
    def test_empty_inline_configs_do_not_read_disk(self, monkeypatch):
        from qwenlivetranslate import settings as st
        st.update(api_key="sk-disk-top", provider_configs={})
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
        from qwenlivetranslate.providers import _resolve
        # 内联 {} 必须生效：env 优先于磁盘旧顶层 key
        r = _resolve({"api_key": "sk-disk-top", "provider_configs": {}}, "qwen_livetranslate")
        assert r["api_key"] == "sk-env"
        # 调用方新 key 不被磁盘旧值吞
        r2 = _resolve({"api_key": "sk-caller-new", "provider_configs": {}}, "qwen_livetranslate")
        assert r2["api_key"] == "sk-env"
        # 无关引擎存在与否不得反转结果
        r3 = _resolve({"api_key": "sk-disk-top",
                       "provider_configs": {"custom_openai": [{"api_key": "x"}]}},
                      "qwen_livetranslate")
        assert r3["api_key"] == r["api_key"]

    def test_no_env_caller_top_key_wins(self, monkeypatch):
        from qwenlivetranslate import settings as st
        st.update(api_key="sk-disk-old", provider_configs={})
        monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
        from qwenlivetranslate.providers import _resolve
        r = _resolve({"api_key": "sk-caller-new", "provider_configs": {}}, "qwen_livetranslate")
        assert r["api_key"] == "sk-caller-new"

    def test_whitespace_model_not_override(self):
        from qwenlivetranslate.providers import _resolve
        r = _resolve({"provider_configs": {"gemini_live_translate": [
            {"model": "   ", "base_url": "  "}]}}, "gemini_live_translate")
        assert r["model"] == "gemini-4-live-translate"
        assert "base_url" not in r


# ====================================================================
# R19 高3：settings 无重复定义 + NaN 拦截 + save 不静默
# ====================================================================
class TestR19H3Settings:
    def test_no_duplicate_definitions(self):
        import ast
        from collections import Counter
        from qwenlivetranslate import settings as st
        src = open(st.__file__, encoding="utf-8").read()
        tree = ast.parse(src)
        top = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        dup = {k: v for k, v in Counter(top).items() if v > 1}
        assert not dup, f"重复定义: {dup}"

    def test_nan_in_profile_dropped_and_save_works(self):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "provider_configs": {"a": [{"t": float("nan")}]}, "theme": "dark"}),
            encoding="utf-8")
        d = st.load()
        assert d["provider_configs"] == {"a": [{}]}
        st.update(theme="light")
        assert st.load()["theme"] == "light", "NaN 砖化写盘未修复"

    def test_save_failure_reports_stderr(self, capsys, monkeypatch):
        from qwenlivetranslate import settings as st
        # 模拟 os.replace 永久失败
        import os as _os
        def boom(*a, **k):
            raise OSError("disk on fire")
        monkeypatch.setattr(_os, "replace", boom)
        st.save(dict(st.load()))
        err = capsys.readouterr().err
        assert "save failed" in err, "save 失败仍完全静默"


# ====================================================================
# R19 中1：init_ui 真实路径的多屏恢复（不手动传假矩形）
# ====================================================================
class TestR19M1RealMultiScreen:
    def test_restore_uses_screen_at_not_primary(self, qapp, monkeypatch):
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        from PySide6.QtCore import QRect, QPoint
        from PySide6.QtGui import QGuiApplication

        class FakeScreen:
            def __init__(self, geo):
                self._geo = geo

            def availableGeometry(self):
                return self._geo

        left_screen = FakeScreen(QRect(-1920, -1080, 1920, 1080))
        monkeypatch.setattr(QGuiApplication, "screenAt",
                            staticmethod(lambda pt: left_screen
                                         if pt.x() < 0 else None))
        monkeypatch.setattr(QGuiApplication, "screens",
                            staticmethod(lambda: [left_screen]))
        o = O.CaptionOverlay(dict(st.load(), win_x=-1900, win_y=-200))
        # 走真实 init_ui 路径（构造即调用）；主屏矩形是 0 起点也应恢复负坐标。
        # offscreen 平台 move 后 y 有几像素偏移（窗口 frame 计算），容差判定
        assert o.x() == -1900 and abs(o.y() - (-200)) <= 10
        o.close()


# ====================================================================
# R19 中2/3：收尾串行化 + 重连 join 推流线程
# ====================================================================
class TestR19M2TeardownSerialization:
    def test_start_waits_for_teardown(self, fakes, monkeypatch):
        """stop 收尾进行中立刻 start：新 capture.start 必须等收尾完成。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient

        order = []

        class SlowCloseClient(FakeClient):
            def close(self):
                order.append("close-begin")
                time.sleep(0.3)
                order.append("close-end")
                super().close()

        class OrderCap:
            def __init__(self, **k):
                pass

            def start(self):
                order.append("capture-start")

            def stop(self):
                pass

            def read_chunk(self):
                return b""

        monkeypatch.setattr(CTRL, "build_engine",
                            lambda cfg, cb: SlowCloseClient(*cb[:4], on_disconnect=cb[4]))
        monkeypatch.setattr(CTRL, "AudioCapture", OrderCap)
        c = CTRL.SessionController(on_event=lambda k, p: None)
        assert c.start()
        threading.Thread(target=c.stop, daemon=True).start()
        time.sleep(0.05)   # stop 已进入 close
        t2 = threading.Thread(target=c.start, daemon=True)
        t2.start()
        t2.join(timeout=5)
        time.sleep(0.2)
        assert "close-end" in order and order.count("capture-start") == 2
        # 第二次 capture-start（新会话）必须在 close-end 之后
        last_start = len(order) - 1 - order[::-1].index("capture-start")
        assert order.index("close-end") < last_start, \
            f"新采集器抢在旧收尾之前: {order}"
        c.stop()

    def test_reconnect_joins_push_thread(self, fakes, monkeypatch):
        from qwenlivetranslate import controller as CTRL
        # R20-M10：删去先直改再 monkeypatch 的污染（记录的"原值"已被改写）
        monkeypatch.setattr(CTRL.SessionController, "RECONNECT_BACKOFF", (0.2, 0.3, 0.4))
        joined = []
        from conftest import FakeClient

        class TrackClient(FakeClient):
            pass

        c = CTRL.SessionController(on_event=lambda k, p: None)
        assert c.start()
        push_t = c._push_thread
        assert push_t is not None
        orig_join = push_t.join

        def track_join(timeout=None):
            joined.append(True)
            return orig_join(timeout=timeout)

        push_t.join = track_join
        c._on_unexpected_disconnect(1006, "unit")
        assert _wait(lambda: c.state == CTRL.ST_RUNNING, timeout=4)
        assert joined, "重连清理未 join 推流线程"
        c.stop()


# ====================================================================
# R19 中4：realtime_client 残余 null/类型/wss
# ====================================================================
class TestR19M4ClientHardening:
    def _client(self):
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
        c.api_key_override = "sk-x"
        c.model = None
        return c

    def test_failed_error_null(self):
        c = self._client()
        c._on_message(None, json.dumps({
            "type": "conversation.item.input_audio_transcription.failed",
            "item_id": "a", "error": None}))

    def test_non_str_delta_and_text(self):
        c = self._client()
        c._on_message(None, json.dumps({
            "type": "conversation.item.input_audio_transcription.delta",
            "item_id": "a", "delta": 123}))
        c._on_message(None, json.dumps({
            "type": "response.text.delta", "response_id": "r", "delta": {"x": 1}}))
        c._on_message(None, json.dumps({
            "type": "response.text.done", "response_id": "r", "text": 42}))

    def test_ws_scheme_rejected(self):
        c = self._client()
        c.ws_url = "ws://evil.example.com/rt"
        assert c.connect(timeout=0.1) is False
        c.ws_url = "ws://127.0.0.1:9000/rt"   # 回环放行（会走到 key/网络分支）
        # 只验证不因 scheme 被拒：connect 会尝试真连接，这里不跑网络
        import urllib.parse as up
        assert up.urlsplit(c.ws_url).hostname == "127.0.0.1"

    def test_model_url_encoded(self):
        c = self._client()
        c.model = "a/b c"
        assert "model=a%2Fb%20c" in c._compose_ws_url(None)


# ====================================================================
# R19 中5/6：console 竞态守卫 / 同域生效 URL / 只读 MT / key 灯
# ====================================================================
class TestR19M5M6Console:
    def test_same_domain_uses_effective_url(self, qapp):
        """P4 改写：即使 ASR/MT 配置相同 base_url，两档 Key 仍完全独立、互不跟随。"""
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        from qwenlivetranslate.providers import _resolve
        st.update(engine_mode="separated",
                  asr_provider="custom_openai_asr", mt_provider="custom_openai",
                  provider_configs={
                      "custom_openai_asr": [{"base_url": "https://api.openai.com/v1",
                                             "model": "whisper-1", "api_key": "sk-asr"}],
                      "custom_openai": [{"base_url": "https://api.openai.com/v1",
                                         "model": "gpt-4o-mini", "api_key": "sk-mt"}],
                  })
        win = C.Console()
        assert not hasattr(win, "_same_domain")
        cfg = st.load()
        assert _resolve(cfg, "custom_openai_asr")["api_key"] == "sk-asr"
        assert _resolve(cfg, "custom_openai")["api_key"] == "sk-mt"
        win.overlay.close(); win.close()

    def test_mt_key_readonly_when_same_vendor(self, qapp):
        """P4 改写：任意 ASR×MT 组合下「翻译 Key」框始终可编辑且无「自动同步」文案。"""
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        st.update(engine_mode="separated",
                  provider_configs={
                      "custom_openai_asr": [{"base_url": "https://api.openai.com/v1"}],
                      "custom_openai": [{"base_url": "https://api.openai.com/v1"}],
                  })
        win = C.Console()
        win.show()
        qapp.processEvents()
        for a_idx in range(win.cmb_asr.count()):
            win.cmb_asr.setCurrentIndex(a_idx)
            for m_idx in range(win.cmb_mt.count()):
                win.cmb_mt.setCurrentIndex(m_idx)
                qapp.processEvents()
                assert not win.edit_mkey.isReadOnly()
                assert "自动同步" not in win.edit_mkey.placeholderText()
        win.overlay.close(); win.close()

    def test_separated_key_light_ignores_dashscope_top(self, qapp, monkeypatch):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        for env in ("SILICONFLOW_API_KEY", "ZHIPU_API_KEY", "GLM_API_KEY"):
            monkeypatch.delenv(env, raising=False)
        st.update(engine_mode="separated", api_key="sk-dash-only", provider_configs={})
        win = C.Console()
        assert not win._has_any_key(), "分离式被顶层 DashScope key 误导亮绿灯"
        # R20-M10：补文案断言（旧版只测 _has_any_key，漏掉红灯配「已保存」文案）
        assert "缺" in win.lbl_key.text(), win.lbl_key.text()
        assert "已保存" not in win.lbl_key.text()
        # 只读检查不得有写副作用
        assert win.cfg.get("provider_configs") == {}
        win.overlay.close(); win.close()

    def test_start_stop_pending_guard(self, qapp, monkeypatch):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        gate = threading.Event()
        starts = []

        def slow_start():
            starts.append(1)
            gate.wait(2)
            return True

        monkeypatch.setattr(win.ctrl, "start", slow_start)
        win._on_start_stop()          # start 在飞（state 仍 IDLE）
        win._on_start_stop()          # 连点：旧版会再起一个 ctrl-start
        time.sleep(0.15)
        assert len(starts) == 1, "连点塞了第二个 ctrl-start"
        gate.set()
        win.overlay.close(); win.close()


# ====================================================================
# R19 中7/8：ASR 关闭期不打新 HTTP / worker 复用清队列
# ====================================================================
class TestR19M7M8Workers:
    def test_close_stops_issuing_new_http(self):
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream
        calls = []
        gate = threading.Event()

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                calls.append(1)
                gate.wait(3)
                return "x"

        st = BatchAsrStream(Client(), lambda *a: None, lambda m: None, lambda m: None)
        assert st.connect()
        for _ in range(6):
            st._on_segment(b"\x00" * 320)
        # R21-M8：gate 全程阻塞到 close 返回后才放——阶段1 限时（0.3s）
        # 后必须放弃余段。旧版 len(calls)<6 在 maxsize=3 下数学恒真
        # （最多 1 在途+3 队列=4），且 gate 提前 set 让 worker 跑完全部。
        from qwenlivetranslate.providers.asr import http_batch as HB
        orig = HB._DRAIN_TAIL_S
        HB._DRAIN_TAIL_S = 0.3
        try:
            t0 = time.time()
            st.close()
            elapsed = time.time() - t0
        finally:
            HB._DRAIN_TAIL_S = orig
        assert elapsed < 5, f"close 耗时 {elapsed:.1f}s"
        assert len(calls) == 1, f"关闭期发起了 {len(calls)} 次识别（期望仅在途 1 次）"
        gate.set()   # 释放在途请求，让 worker 线程收尾
        assert st._closed.is_set()

    def test_speech_started_gated_after_close(self):
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream
        msgs = []

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                return "x"

        st = BatchAsrStream(Client(), lambda *a: None, msgs.append, lambda m: None)
        assert st.connect()
        st.close()
        st._on_speech_started()
        assert msgs == [], "关闭后仍发 🎤 状态"

    def test_worker_restart_clears_queue(self):
        from qwenlivetranslate.providers.translation_worker import TranslationWorker
        gate = threading.Event()
        outs = []

        class SlowTr:
            def translate(self, text, s, t, is_stale=None):
                gate.wait(2)
                return text

        w = TranslationWorker(SlowTr(), lambda t, f: outs.append(t), lambda m: None)
        w.start()
        # R21-M8：提交 3 条——1 条在途卡 gate，2 条滞留队列（旧版只提交
        # 1 条，队列本就空，start() 清队列分支从未执行）
        w.submit("stale1")
        w.submit("stale2")
        w.submit("stale3")
        time.sleep(0.1)
        assert not w._q.empty(), "测试前提：队列必须有残留"
        w.stop()               # 在途被 stop 抑制；队列残留 2 条
        gate.set()
        outs.clear()
        w.start()              # 复用：必须清掉队列里的 stale2/stale3
        w.submit("fresh")
        time.sleep(0.4)
        w.stop()
        assert outs == ["fresh"], f"复用 worker 串了旧句: {outs}"


# ====================================================================
# R19 低危
# ====================================================================
class TestR19Low:
    def test_overlay_status_plaintext(self, qapp):
        from PySide6.QtCore import Qt
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        o = O.CaptionOverlay(st.load())
        assert o.lbl_status.textFormat() == Qt.PlainText
        o.close()

    def test_safe_cell_tab_prefix(self):
        from qwenlivetranslate import history
        assert history._safe_cell("\t=1+1").startswith("'")
        assert history._safe_cell("\r=1+1").startswith("'")
        assert history._safe_cell("  =1+1").startswith("'")

    def test_netutil_default_port_same_origin(self):
        import urllib.request
        import urllib.error
        from qwenlivetranslate.providers.netutil import _NoCrossOriginRedirect, is_secure_url
        h = _NoCrossOriginRedirect()
        req = urllib.request.Request("https://api.example.com/v1")
        out = h.redirect_request(req, None, 302, "Found", {},
                                 "https://api.example.com:443/v2")
        assert out is not None, ":443 与缺省端口应视为同源"
        # 坏端口不抛未捕获 ValueError
        try:
            h.redirect_request(urllib.request.Request("https://api.example.com:bad/v1"),
                               None, 302, "F", {}, "https://api.example.com/x")
            raised = False
        except urllib.error.HTTPError:
            raised = True
        assert raised
        assert not is_secure_url("https://x.com/\r\nInjected: 1")

    def test_engine_mode_echo_no_settings_write(self, qapp):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import console as C
        st.update(engine_mode="separated")
        before = st.SETTINGS_PATH.stat().st_mtime_ns
        win = C.Console()
        qapp.processEvents()
        after = st.SETTINGS_PATH.stat().st_mtime_ns
        assert after == before, "启动回显无谓重写了 settings.json"
        win.overlay.close(); win.close()

    def test_ci_judge_no_tests_ran_only_summary(self, tmp_path, monkeypatch):
        import ci_judge
        monkeypatch.chdir(tmp_path)
        (tmp_path / "pytest_out.txt").write_text(
            "note: no tests ran in helper\n53 passed in 7.89s\n", encoding="utf-8")
        assert ci_judge.main() == 0, "测试 stdout 的同形字面量误判红"
