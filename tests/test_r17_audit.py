# -*- coding: utf-8 -*-
"""R17：Antigravity 第三方审计（G-审计）修复项的回归测试。

覆盖 H1~H6、M1~M15 与关键低危项——每一条断言针对旧实现的真实缺陷
（修复前运行应红，修复后绿），防止回退。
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
# H1 前缀 diff（overlay）
# ====================================================================
class TestH1PrefixDiff:
    def test_incremental_append_not_full_rewrite(self, qapp):
        """续帧必须走增量分支（只插新增尾部），而不是整句重写 fallback。"""
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        o = O.CaptionOverlay(st.load())
        h = lambda s: f"<span style='color:#FFFFFF'>{s}</span>"
        r1 = o._stream(o.trn_browser, o._trn_state, h("Hello"), True, "Hello")
        r2 = o._stream(o.trn_browser, o._trn_state, h("Hello world"), True, "Hello world")
        r3 = o._stream(o.trn_browser, o._trn_state,
                       h("Hello world & more"), True, "Hello world & more")
        # 首帧整句写入（False），续帧必须走增量（True）
        assert (r1, r2, r3) == (False, True, True), "续帧走了 fallback 整句重写"
        assert o.trn_browser.toPlainText().strip() == "Hello world & more"
        # 前缀被改写（服务器回改）→ fallback 替换，文本仍正确
        r4 = o._stream(o.trn_browser, o._trn_state, h("Rewritten"), True)
        assert r4 is False
        assert o.trn_browser.toPlainText().strip() == "Rewritten"
        o.close()

    def test_special_chars_and_leading_space(self, qapp):
        """增量走 insertText：HTML 实体（& < >）与续帧前导空格原样保留。"""
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        o = O.CaptionOverlay(st.load())
        h = lambda s: f"<span style='color:#FFFFFF'>{O._esc(s)}</span>"
        o._stream(o.trn_browser, o._trn_state, h("a < b"), True, "a < b")
        o._stream(o.trn_browser, o._trn_state, h("a < b && c > d"), True)
        assert o.trn_browser.toPlainText().strip() == "a < b && c > d"
        # 开标签变了（颜色/字体变化）→ 不能按旧前缀直接追加
        r = o._stream(o.trn_browser, o._trn_state,
                      "<span style='color:#FF0000'>" + O._esc("a < b && c > d!") + "</span>", True)
        assert r is False
        assert o.trn_browser.toPlainText().strip() == "a < b && c > d!"
        o.close()


# ====================================================================
# H2 动画悬空引用（overlay）
# ====================================================================
class TestH2FadeAnimation:
    def test_repeated_fade_no_dangling(self, qapp):
        """淡出结束再显示再淡出——旧版 DeleteWhenStopped 二次 stop 抛 RuntimeError。"""
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        o = O.CaptionOverlay(st.load())
        o.show()
        o.setWindowOpacity(1.0)
        for _ in range(3):
            o.fade_out_and_hide()
            deadline = time.time() + 1.5
            while o.isVisible() and time.time() < deadline:
                qapp.processEvents()
                time.sleep(0.01)
            assert not o.isVisible()
            o.show_caption()
            qapp.processEvents()
            assert o.isVisible()
        o.close()


# ====================================================================
# H3 主线程阻塞 / 关闭丢末句 / VAD 锁内回调
# ====================================================================
class TestH3Threading:
    def test_vad_callback_outside_lock(self):
        from qwenlivetranslate.providers.vad import VadSegmenter
        seen = {"reentrant": None}

        def on_seg(_pcm):
            # 回调里尝试拿锁：拿得到说明回调在锁外
            got = v._lock.acquire(blocking=False)
            seen["reentrant"] = got
            if got:
                v._lock.release()

        import array
        import math
        tone = array.array(
            "h", [int(8000 * math.sin(i * 0.05)) for i in range(1600)]).tobytes()
        silence = b"\x00" * 3200
        v = VadSegmenter(lambda: None, on_seg)
        for _ in range(10):
            v.feed(silence)
        for _ in range(3):
            v.feed(tone)
        for _ in range(5):
            v.feed(silence)
        assert seen["reentrant"] is True, "on_segment 仍在锁内执行"

    def test_pipeline_close_flushes_tail_to_worker(self):
        """close()：先停 ASR（flush 尾句入队）→ drain → 停 worker，末句译文不丢。"""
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
                self._closed = False

            def connect(self, timeout=15):
                self.connected.set()
                self.session_ready.set()
                return True

            def push_audio(self, pcm):
                pass

            def close(self):
                # 模拟 vad.flush：关闭时吐出最后一句
                if not self._closed and self.on_source:
                    self.on_source(None, "tail sentence", True)
                self._closed = True

        class FakeMt:
            model = "FM"

            def translate(self, text, s, t, is_stale=None):
                return f"译:{text}"

        cb = (lambda sp, t, f, uid=None: events.append(("src", t, uid)),
              lambda t, f, uid=None: events.append(("trn", t, uid)),
              lambda m: events.append(("st", m)),
              lambda m: events.append(("err", m)),
              lambda c, m: events.append(("disc", c)))
        fa = FakeAsr()
        pipe = SeparatedPipeline(fa, FakeMt(), cb)
        assert pipe.connect()
        pipe.close()
        trns = [e for e in events if e[0] == "trn"]
        assert ("trn", "译:tail sentence", 1) in trns, f"末句译文丢失: {events}"

    def test_console_start_stop_non_blocking(self, qapp, monkeypatch):
        """_on_start_stop 必须立即返回（耗时操作在后台线程）。"""
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        gate = threading.Event()
        called = threading.Event()

        def slow_start():
            called.set()
            gate.wait(2.0)
            return True

        monkeypatch.setattr(win.ctrl, "start", slow_start)
        t0 = time.perf_counter()
        win._on_start_stop()
        assert time.perf_counter() - t0 < 0.5, "主线程被 ctrl.start 阻塞"
        assert called.wait(1.0)
        # R18-M1：连接期按钮文案改「取消连接」且保持可点（旧版 disabled，
        # 15s 握手期无法取消）
        assert win.btn_start.text() == "取消连接" and win.btn_start.isEnabled()
        gate.set()
        win.overlay.close()
        win.close()


# ====================================================================
# H4 _on_engine_key_edited 绕锁整包覆盖 / 忽略 provider_indices / 空改也重启
# ====================================================================
class TestH4EngineKeyEdit:
    def _win(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.show()
        qapp.processEvents()
        win.cmb_engine_mode.setCurrentIndex(1)
        qapp.processEvents()
        return win

    def test_concurrent_field_not_clobbered(self, qapp):
        """编辑引擎 key 不得回滚其它字段（旧版整包快照写回）。"""
        from qwenlivetranslate import settings as st
        win = self._win(qapp)
        win.cmb_asr.setCurrentIndex(0)
        qapp.processEvents()
        st.update(theme="light", win_x=123)
        win.edit_ekey.setText("sk-abc")
        win._on_engine_key_edited()
        data = st.load()
        assert data["theme"] == "light" and data["win_x"] == 123
        assert data["provider_configs"]["custom_openai_asr"][0]["api_key"] == "sk-abc"
        # 内存 cfg 同步
        assert win.cfg["provider_configs"]["custom_openai_asr"][0]["api_key"] == "sk-abc"
        win.overlay.close(); win.close()

    def test_respects_provider_index_and_no_restart_when_unchanged(self, qapp, monkeypatch):
        """写 provider_indices 指向的档；值不变不触发重启。"""
        from qwenlivetranslate import settings as st
        win = self._win(qapp)
        pid = win.cmb_asr.currentData()
        mt_pid = win.cmb_mt.currentData()
        # 造两档：第 2 档（idx=1）为当前档（同域 MT 档同样已有该 key，
        # 这样"值未变"时两个目标档都无变化）
        profs = [{"api_key": "sk-first"}, {"api_key": "sk-second"}]
        st.update(provider_configs={pid: profs, mt_pid: profs},
                  provider_indices={pid: 1, mt_pid: 1})
        win.cfg = st.load()
        win._refresh_engine_key()
        assert win.edit_ekey.text() == "sk-second"  # 回显当前档
        restarts = {"n": 0}
        monkeypatch.setattr(win, "_restart_if_running", lambda: restarts.__setitem__("n", restarts["n"] + 1))
        win._on_engine_key_edited()                 # 值未变 → 不重启
        assert restarts["n"] == 0
        win.edit_ekey.setText("sk-third")
        win._on_engine_key_edited()
        assert restarts["n"] == 1
        cfgs = st.load()["provider_configs"][pid]
        assert cfgs[0]["api_key"] == "sk-first"     # 第 1 档未被误改
        assert cfgs[1]["api_key"] == "sk-third"     # 写入当前档
        win.overlay.close(); win.close()


# ====================================================================
# H5 start 失败分支 token 校验
# ====================================================================
class TestH5StartToken:
    def test_stale_connect_failure_does_not_override_idle(self, fakes, monkeypatch):
        """连接中的旧尝试在用户停止后才失败：不得把 IDLE 覆盖成 ERROR。"""
        from qwenlivetranslate import controller as CTRL
        from conftest import FakeClient

        class SlowFail(FakeClient):
            def connect(self, timeout=15.0):
                time.sleep(0.4)
                return False

        monkeypatch.setattr(CTRL, "build_engine", lambda cfg, cb: SlowFail(*cb[:4], on_disconnect=cb[4]))
        states = []
        c = CTRL.SessionController(on_event=lambda k, p: states.append(p) if k == "state" else None)
        t = threading.Thread(target=c.start, daemon=True)
        t.start()
        time.sleep(0.1)
        c.stop()
        t.join(timeout=3)
        time.sleep(0.1)
        assert c.state == CTRL.ST_IDLE
        assert states[-1] == CTRL.ST_IDLE, f"旧尝试把状态覆盖了: {states}"


# ====================================================================
# H6 utt_id 配对（pipeline + console）
# ====================================================================
class TestH6UttIdPairing:
    def test_pipeline_assigns_ids_and_console_pairs_by_id(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        win._hist_store = _MemHist()
        # 模拟分离式事件：原文 utt 1、2；只有 utt 2 的译文（utt 1 被 MT 丢弃）
        win._enqueue("source", (None, "first sentence", True, 1))
        win._enqueue("source", (None, "second sentence", True, 2))
        win._enqueue("translation", ("第二句译文", True, 2))
        win._drain()
        rows = win._hist_store.rows
        assert len(rows) == 1
        assert rows[0]["original"] == "second sentence"   # 旧版 FIFO 会配成 first
        assert rows[0]["translation"] == "第二句译文"
        # utt 1 的原文仍留在队列，等它的译文（或 30s 过期）
        assert [p["id"] for p in win._pending_srcs] == [1]
        win.overlay.close(); win.close()

    def test_qwen_path_without_id_still_fifo(self, qapp):
        from qwenlivetranslate import console as C
        win = C.Console()
        win.timer.stop()
        win._hist_store = _MemHist()
        win._enqueue("source", (None, "one", True))
        win._enqueue("source", (None, "two", True))
        win._enqueue("translation", ("一", True))
        win._enqueue("translation", ("二", True))
        win._drain()
        assert [r["original"] for r in win._hist_store.rows] == ["one", "two"]
        win.overlay.close(); win.close()


class _MemHist:
    def __init__(self):
        self.rows = []

    def add(self, **kw):
        self.rows.append(kw)
        return len(self.rows)


# ====================================================================
# M1 response.text.done 聚合字典泄漏
# ====================================================================
class TestM1RespTextLeak:
    def test_done_with_text_still_pops(self, qapp):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient.__new__(RC.LiveTranslateClient)
        out = []
        c.on_translation = lambda t, final=False: out.append((t, final))
        c.on_status = lambda m: None
        c.on_error = lambda m: None
        c._closed = threading.Event()
        c._asr_items = {}
        c._resp_text = {}
        c.session_ready = threading.Event()
        c.connected = threading.Event()
        c.session_id = None
        c._on_message(None, json.dumps({"type": "response.text.delta",
                                        "response_id": "r1", "delta": "Hel"}))
        c._on_message(None, json.dumps({"type": "response.text.done",
                                        "response_id": "r1", "text": "Hello"}))
        assert c._resp_text == {}, "text.done 带 text 时聚合字典未清理"


# ====================================================================
# M2 BatchAsrStream：后台 worker + 队列丢弃 + 429/5xx 重试
# ====================================================================
class TestM2BatchAsrWorker:
    def _stream(self, client, srcs, errs, **kw):
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream
        st = BatchAsrStream(client, lambda sp, t, f: srcs.append(t),
                            lambda m: None, errs.append,
                            retry_backoffs=(0.01, 0.02), **kw)
        return st

    def test_worker_thread_processes_and_retries_429(self):
        from qwenlivetranslate.providers.mt.errors import TranslateError

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def __init__(self):
                self.calls = 0

            def transcribe(self, wav):
                self.calls += 1
                if self.calls < 3:
                    raise TranslateError("http", "rate limited", 429)
                return "hello"

        srcs, errs = [], []
        st = self._stream(Client(), srcs, errs)
        assert st.connect()
        st._on_segment(b"\x00" * 320)
        assert _wait(lambda: srcs == ["hello"], timeout=3)
        assert st._client.calls == 3 and errs == []
        st.close()

    def test_queue_full_drops_oldest_and_close_flushes(self):
        gate = threading.Event()

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                gate.wait(2)
                return "x"

        srcs, errs = [], []
        st = self._stream(Client(), srcs, errs)
        assert st.connect()
        for _ in range(8):               # 远超队列上限（3）+ 1 在途
            st._on_segment(b"\x00" * 320)
        assert st.dropped >= 4
        gate.set()
        st.close()                        # 不挂死：等 worker 排空后返回
        assert st._q.empty()

    def test_close_flushes_vad_tail(self):
        from qwenlivetranslate.providers.vad import VadSegmenter  # noqa: F401 — 确认依赖存在
        import array
        import math

        class Client:
            api_key = "sk-x"
            model = "m"
            base_url = "https://api.example.com/v1"

            def transcribe(self, wav):
                return "tail-ok"

        srcs, errs = [], []
        st = self._stream(Client(), srcs, errs)
        assert st.connect()
        tone = array.array(
            "h", [int(9000 * math.sin(i * 0.05)) for i in range(1600)]).tobytes()
        for _ in range(10):
            st.push_audio(b"\x00" * 3200)
        for _ in range(3):
            st.push_audio(tone)          # 语音但未静音断句 → 留在 vad 缓冲
        st.close()                        # flush 应把尾巴吐出并识别
        assert _wait(lambda: "tail-ok" in srcs, timeout=3)


# ====================================================================
# M3 TranslationWorker：stop 后在途译文不回调；退避可打断；drain
# ====================================================================
class TestM3WorkerStop:
    def test_no_callback_after_stop_and_drain(self):
        from qwenlivetranslate.providers.translation_worker import TranslationWorker

        gate = threading.Event()
        entered = threading.Event()
        outs = []

        class SlowTr:
            def translate(self, text, s, t, is_stale=None):
                entered.set()
                gate.wait(2)
                return "译"

        w = TranslationWorker(SlowTr(), lambda t, f: outs.append(t), lambda m: None)
        w.start()
        w.submit("hi")
        assert entered.wait(1)
        threading.Timer(0.15, gate.set).start()
        w.stop()
        time.sleep(0.2)
        assert outs == [], "stop 之后在途译文仍回调了"

    def test_drain_waits_for_all(self):
        from qwenlivetranslate.providers.translation_worker import TranslationWorker
        outs = []

        class Tr:
            def translate(self, text, s, t, is_stale=None):
                time.sleep(0.15)
                return "译:" + text

        w = TranslationWorker(Tr(), lambda t, f, uid: outs.append((t, uid)),
                              lambda m: None)
        w.start()
        w.submit("a", 1)
        w.submit("b", 2)
        assert w.drain(timeout=3) is True
        assert sorted(outs) == [("译:a", 1), ("译:b", 2)]
        w.stop()

    def test_backoff_interruptible(self):
        from qwenlivetranslate.providers.translation_worker import TranslationWorker
        from qwenlivetranslate.providers.mt.errors import TranslateError

        class ErrTr:
            def translate(self, text, s, t, is_stale=None):
                raise TranslateError("network", "down")

        w = TranslationWorker(ErrTr(), lambda t, f: None, lambda m: None)
        w.start()
        w.submit("x")
        time.sleep(0.15)          # 已在 0.5s 退避等待中
        t0 = time.perf_counter()
        w.stop()
        assert time.perf_counter() - t0 < 0.4, "stop 被退避 sleep 拖住"


# ====================================================================
# M4 openai_compat content: null
# ====================================================================
class TestM4ContentNull:
    def test_null_content_is_permanent_not_typeerror(self):
        import io
        from unittest import mock
        from qwenlivetranslate.providers.mt import openai_compat as OC
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        from qwenlivetranslate.providers.mt.errors import TranslateError

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        body = json.dumps({"choices": [{"message": {"content": None,
                                                    "reasoning_content": "..."}}]}).encode()
        t = OpenAICompatTranslator("sk-x", "m", base_url="https://api.example.com/v1")
        with mock.patch.object(OC, "safe_urlopen", return_value=FakeResp(body)):
            with pytest.raises(TranslateError) as ei:
                t.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent" and not ei.value.retryable

    def test_plain_http_remote_rejected(self):
        from qwenlivetranslate.providers.mt.openai_compat import OpenAICompatTranslator
        from qwenlivetranslate.providers.mt.errors import TranslateError
        t = OpenAICompatTranslator("sk-secret", "m", base_url="http://api.example.com/v1")
        with pytest.raises(TranslateError) as ei:
            t.translate("hi", "en", "zh")
        assert ei.value.kind == "permanent"
        assert "https" in ei.value.user_message()
        ok, msg = t.test_connection()
        assert not ok and "https" in msg
        # 本机回环放行（本地 Ollama 等）
        from qwenlivetranslate.providers.netutil import is_secure_url
        assert is_secure_url("http://127.0.0.1:11434/v1")
        assert is_secure_url("http://localhost:8000/v1")
        assert not is_secure_url("http://192.168.1.5:8000/v1")


# ====================================================================
# M5 close 握手期也要关 ws；关闭后不弹错
# ====================================================================
class TestM5CloseDuringHandshake:
    def test_close_unconnected_ws_still_closes(self, qapp):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient.__new__(RC.LiveTranslateClient)
        closed = {"n": 0}

        class WS:
            def close(self):
                closed["n"] += 1

        c.ws = WS()
        c.connected = threading.Event()      # 未连接（握手期）
        c.session_ready = threading.Event()
        c._closed = threading.Event()
        c.on_error = lambda m: None
        c.on_status = lambda m: None
        c.session_id = None
        c._asr_items = {}
        c._resp_text = {}
        c.close()
        assert closed["n"] == 1, "握手期 close 没关 ws"
        assert c._closed.is_set()

    def test_late_error_after_close_suppressed(self):
        from qwenlivetranslate import realtime_client as RC
        c = RC.LiveTranslateClient.__new__(RC.LiveTranslateClient)
        errs = []
        c.on_error = errs.append
        c.on_status = lambda m: None
        c._closed = threading.Event()
        c._closed.set()
        c.connected = threading.Event()
        c.session_ready = threading.Event()
        c._on_ws_error(None, "boom")
        assert errs == []


# ====================================================================
# M7 vocab_view 搜索态删除 + id
# ====================================================================
class TestM7VocabView:
    def test_delete_in_search_keeps_query_and_id(self, qapp, tmp_path, monkeypatch):
        from qwenlivetranslate import vocabulary as V
        from qwenlivetranslate.vocab_view import VocabView
        s = V.VocabStore(tmp_path / "v.db")
        s.record_sentence("pointer arithmetic advanced", "指针")
        s.record_sentence("recursion depth", "递归")
        monkeypatch.setattr(V, "_STORE", s)
        monkeypatch.setattr("qwenlivetranslate.vocab_view.QMessageBox.question",
                            lambda *a, **k: __import__("PySide6.QtWidgets", fromlist=["QMessageBox"]).QMessageBox.Yes)
        w = VocabView()
        w.edit_search.setText("pointer")
        w._do_search()
        assert w.table.rowCount() == 1
        from PySide6.QtCore import Qt
        wid = w.table.item(0, 0).data(Qt.UserRole)
        assert isinstance(wid, int)
        w.table.selectRow(0)
        w._delete_selected()
        # 仍在搜索态：查询词保留，结果集为该搜索的剩余（0 条）
        assert w._mode == "search" and w._query == "pointer"
        assert w.table.rowCount() == 0
        assert w.table.isColumnHidden(2) is True
        assert "pointer" not in {r["word"] for r in s.recent()}
        assert s.count() >= 1  # 其它词未受影响（recursion/advanced 等）
        w.close()
        s.close()


# ====================================================================
# M8 Unicode 词提取
# ====================================================================
class TestM8UnicodeWords:
    def test_madchen_and_cyrillic(self):
        from qwenlivetranslate import settings as st
        st.update(vocab_freq_cutoff=5000)
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        c = V.VocabStore.extract_candidates("Mädchen élève приветствие 你好世界")
        assert "mädchen" in c and "élève" in c
        assert "dchen" not in c
        assert "приветствие" in c
        assert "你好世界" not in c


# ====================================================================
# M9 一体化 build_engine 走 _resolve
# ====================================================================
class TestM9ResolveIntegrated:
    def test_provider_config_profile_used(self):
        from qwenlivetranslate import settings as st
        st.update(provider_configs={"qwen_livetranslate": [{"api_key": "sk-prof"}]},
                  provider_indices={"qwen_livetranslate": 0})
        from qwenlivetranslate.providers import build_engine
        eng = build_engine({"engine_mode": "integrated", "api_key": "sk-top"},
                           (lambda *a: None,) * 5)
        assert eng._cfg_api_key == "sk-prof", "一体化分支绕过了 _resolve"

    def test_env_fallback(self, monkeypatch):
        monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-env")
        from qwenlivetranslate.providers import build_engine
        eng = build_engine({"engine_mode": "integrated", "api_key": ""},
                           (lambda *a: None,) * 5)
        assert eng._cfg_api_key == "sk-env"


# ====================================================================
# M10 singleShot 生命周期 / keep_height / 宽度钳制
# ====================================================================
class TestM10Geometry:
    def test_persist_geometry_keep_height(self, qapp):
        from qwenlivetranslate import settings as st
        from qwenlivetranslate import overlay as O
        st.update(height=None, width=820)
        o = O.CaptionOverlay(st.load())
        o.resize(450, 240)
        o._persist_geometry(keep_height=True)
        d = st.load()
        assert d["height"] is None, "纯移动不该固化 height"
        assert d["width"] == O.MIN_W, "宽度应按 MIN_W 钳制"
        o._persist_geometry(keep_height=False)
        assert st.load()["height"] == 240
        o.close()

    def test_stream_scroll_timer_uses_context(self, qapp):
        from qwenlivetranslate import overlay as O
        from qwenlivetranslate import settings as st
        from PySide6.QtCore import Qt
        o = O.CaptionOverlay(st.load())
        # R21-M8：必须真销毁——旧版只 close()（隐藏不销毁），删掉 context
        # 绑定也绿。设 WA_DeleteOnClose + deleteLater 让 C++ 对象真删。
        o.setAttribute(Qt.WA_DeleteOnClose, True)
        h = lambda s: f"<span style='color:#FFF'>{s}</span>"
        o._stream(o.trn_browser, o._trn_state, h("x"), True)
        o.close()
        o.deleteLater()
        qapp.processEvents()   # 销毁执行
        try:
            qapp.processEvents()   # 挂起的 singleShot 触发：context 绑定应已取消
        except RuntimeError:
            pytest.fail("销毁后的定时器回调仍执行并抛错")


# ====================================================================
# M11 降级实现接口完整
# ====================================================================
class TestM11NullStores:
    def test_null_store_and_vocab(self):
        from qwenlivetranslate import history
        from qwenlivetranslate import vocabulary as V
        ns = history._NullStore()
        with pytest.raises(RuntimeError):
            ns.export_xlsx("x.xlsx")
        with pytest.raises(RuntimeError):
            ns.export_csv("x.csv")
        nv = V._NullVocab()
        assert nv.purge_common() == 0
        with pytest.raises(RuntimeError):
            nv.export_anki_tsv("x.txt")


# ====================================================================
# M12 隔离 / M13 gitignore / M14 无 key connect 失败
# ====================================================================
class TestM12toM14:
    def test_settings_isolated_from_repo(self):
        from qwenlivetranslate import settings as st
        p = str(st.SETTINGS_PATH)
        assert "settings.json" in p and ("pytest" in p.lower() or "tmp" in p.lower())
        assert st._base_dir() != __import__("pathlib").Path(
            __file__).resolve().parent.parent

    def test_gitignore_runtime_files(self):
        from pathlib import Path
        gi = (Path(__file__).resolve().parent.parent / ".gitignore").read_text(
            encoding="utf-8")
        for pat in ("vocabulary.db-shm", "vocabulary.db-wal", "crash.log", "pytest_out.txt"):
            assert pat in gi

    def test_batch_asr_connect_without_key_fails(self):
        from qwenlivetranslate.providers.asr.http_batch import BatchAsrStream, HttpBatchAsr
        errs = []
        st = BatchAsrStream(HttpBatchAsr("", "m"), lambda *a: None,
                            lambda m: None, errs.append)
        assert st.connect() is False
        assert errs and "key" in errs[0].lower()
        # 非 https 也拒绝
        errs2 = []
        st2 = BatchAsrStream(HttpBatchAsr("sk-x", "m", base_url="http://evil.example.com/v1"),
                             lambda *a: None, lambda m: None, errs2.append)
        assert st2.connect() is False
        assert "https" in errs2[0]

    def test_multipart_field_sanitized(self):
        from qwenlivetranslate.providers.asr.http_batch import HttpBatchAsr
        import io
        from unittest import mock
        from qwenlivetranslate.providers.asr import http_batch as HB

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        seen = {}

        def fake_urlopen(req, timeout=None):
            seen["body"] = req.data
            return Resp(json.dumps({"text": "ok"}).encode())

        c = HttpBatchAsr("sk-x", "model\r\nX-Injected: 1", "https://api.example.com/v1")
        with mock.patch.object(HB, "safe_urlopen", lambda req, timeout=None: fake_urlopen(req, timeout)):
            c.transcribe(b"RIFF")
        # R19 低-20：or 改 and——注入头不得以独立头形式出现，
        # 且清洗后的值必须仍在 model 字段体内
        assert b"X-Injected: 1\r\n\r\n" not in seen["body"]
        assert b"name=\"model\"\r\n\r\nmodel  X-Injected: 1" in seen["body"]  # CRLF→空格
        assert seen["body"].count(b"Content-Disposition") == 2


# ====================================================================
# M15 采集层：下混 / 整数倍重采样
# ====================================================================
class TestM15Capture:
    def test_downmix_and_resample(self):
        import array
        from qwenlivetranslate import capture as CAP
        stereo = array.array("h", [1000, 3000, -1000, 1000]).tobytes()
        mono = CAP.AudioCapture._downmix_to_mono(stereo, 2)
        assert array.array("h", mono).tolist() == [2000, 0]
        # 48k→16k 整数倍：每 3 个取均值
        x = array.array("h", [0, 30, 60, 90, 120, 150, 3, 6, 9]).tobytes()
        y = CAP.AudioCapture()._resample(x, 48000, 16000)
        assert array.array("h", y).tolist() == [30, 120, 6]
        # 非整数倍仍线性插值（长度正确）
        z = CAP.AudioCapture()._resample(array.array("h", range(100)).tobytes(), 44100, 16000)
        assert len(z) // 2 == int(100 / (44100 / 16000))


# ====================================================================
# 低危项：公式注入 / ci_judge / TSV \r / settings 类型校验
# ====================================================================
class TestLowFindings:
    def test_csv_xlsx_formula_injection_guarded(self, tmp_path):
        from qwenlivetranslate import history
        from openpyxl import load_workbook
        s = history.HistoryStore(tmp_path / "h.db")
        s.add("en", "zh", None, "=HYPERLINK(\"http://evil\")", "+cmd", None)
        out = tmp_path / "o.csv"
        s.export_csv(out)
        txt = out.read_text(encoding="utf-8-sig")
        assert "'=HYPERLINK" in txt and "'+cmd" in txt
        xout = tmp_path / "o.xlsx"
        s.export_xlsx(xout)
        ws = load_workbook(xout).active
        vals = [c.value for row in ws.iter_rows(min_row=2) for c in row]
        assert "'=HYPERLINK(\"http://evil\")" in vals and "'+cmd" in vals
        s.close()

    def test_ci_judge_only_trusts_last_line(self, tmp_path, monkeypatch):
        import ci_judge
        monkeypatch.chdir(tmp_path)
        # 测试 stdout 里出现同形文字，但最后一行是失败汇总 → 必须判红
        (tmp_path / "pytest_out.txt").write_text(
            "99 passed\nFAILED tests/x.py::test_a - boom\n1 failed, 52 passed in 3.1s\n",
            encoding="utf-8")
        assert ci_judge.main() == 1
        (tmp_path / "pytest_out.txt").write_text(
            "....\n53 passed, 2 warnings in 7.89s\n", encoding="utf-8")
        assert ci_judge.main() == 0
        (tmp_path / "pytest_out.txt").write_text(
            "....\n53 passed in 7.89s\nno tests ran\n", encoding="utf-8")
        assert ci_judge.main() == 1

    def test_anki_tsv_cr_sanitized(self, tmp_path):
        from qwenlivetranslate import settings as st
        st.update(vocab_freq_cutoff=5000)
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        s = V.VocabStore(tmp_path / "v.db")
        s._conn.execute("INSERT INTO vocabulary(word,context,translation,first_ts)"
                        " VALUES(?,?,?,?)", ("juxtapose", "line1\r\nline2", "并置\t说明", 1.0))
        s._conn.commit()
        out = tmp_path / "a.txt"
        s.export_anki_tsv(out)
        lines = out.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1 and lines[0].count("\t") == 2 and "\r" not in lines[0]
        s.close()

    def test_settings_coerce_bad_types(self, tmp_path):
        from qwenlivetranslate import settings as st
        st.SETTINGS_PATH.write_text(json.dumps({
            "font_scale": "abc", "width": "wide", "provider_configs": [],
            "theme": 123, "height": "tall", "max_lines": 9.7, "show_original": 0,
        }), encoding="utf-8")
        d = st.load()
        assert d["font_scale"] == 1.0 and d["width"] == 820
        assert d["provider_configs"] == {} and d["theme"] == "dark"
        assert d["height"] is None and d["max_lines"] == 9
        assert d["show_original"] is False

    def test_theme_icons_in_private_dir(self, qapp):
        import tempfile
        from qwenlivetranslate import theme
        d = theme.eye_icons(theme.get("dark"))
        base = theme._icon_dir().replace("\\", "/")
        for p in d.values():
            assert p.startswith(base)
            # 产出位于进程私有目录（qlt_icons_*），而非直接落在系统 TEMP 根下
            assert "qlt_eye_" in p
            assert p.rsplit("/", 1)[0] == base


# ====================================================================
# M6 重连原子化（不再闪 IDLE）+ 西语重音词
# ====================================================================
class TestM6ReconnectAtomic:
    def test_reconnect_does_not_flash_idle(self, fakes, monkeypatch):
        from qwenlivetranslate import controller as CTRL
        # R19 低-20：monkeypatch 还原类属性（旧版直接赋值污染后续测试）
        monkeypatch.setattr(CTRL.SessionController, "RECONNECT_BACKOFF", (0.2, 0.3, 0.4))
        events = []
        c = CTRL.SessionController(on_event=lambda k, p: events.append((k, p)))
        assert c.start()
        events.clear()
        c._on_unexpected_disconnect(1006, "unit")
        assert _wait(lambda: any(k == "status" and "已自动重连" in str(p)
                                 for k, p in events), timeout=4)
        states = [p for k, p in events if k == "state"]
        assert CTRL.ST_IDLE not in states, f"重连途中闪了 IDLE: {states}"
        assert states[-1] == CTRL.ST_RUNNING
        c.stop()


class TestUnicodeExtractionExtra:
    def test_spanish_and_short_words(self):
        from qwenlivetranslate import settings as st
        st.update(vocab_freq_cutoff=5000)
        from qwenlivetranslate import vocabulary as V
        V._FREQ_LIST = None
        c = V.VocabStore.extract_candidates("La implementación rápida funciona")
        assert "implementación" in c and "rápida" in c
        assert "la" not in c
