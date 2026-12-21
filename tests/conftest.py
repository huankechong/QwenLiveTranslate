# -*- coding: utf-8 -*-
"""共享 fixture：offscreen Qt 环境 + 假 client/capture 工厂。

真实 WS/音频设备在 CI 不可用——生命周期测试全部走桩。

隔离（G-审计 M12）：autouse 的 `_isolate_user_data` 在每个用例前把
settings / 历史库 / 生词库 / 数据目录全部指到该用例专属的 tmp_path，
并在结束后恢复现场：
- 测试不再读写仓库里的 settings.json / *.db（旧版 test_ui_smoke 会真实
  污染本机配置与词库）；
- 网络探活类用例（test_test_connection_facade / 各引擎 test_connection）
  通过 `_no_network` 拦截 socket.connect，外网不可达时确定性走失败分支
  而不是挂 8s 超时或把外网状态带进断言。
"""
import os
import socket
import sys
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SRC = os.path.join(_ROOT, "src")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def isolate_user_data(tmp_path, monkeypatch):
    """每条用例独立的数据目录：settings.json / history / vocabulary 均隔离。"""
    from qwenlivetranslate import settings as st
    from qwenlivetranslate import history
    from qwenlivetranslate import vocabulary as V

    monkeypatch.setattr(st, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(st, "_BASE_DIR_CACHE", tmp_path, raising=False)
    # 库单例与模块级缓存清零，避免跨用例串数据
    for mod in (history, V):
        monkeypatch.setattr(mod, "_STORE", None, raising=False)
    monkeypatch.setattr(V, "_FREQ_LIST", None, raising=False)
    monkeypatch.setattr(V, "_FREQ_CACHE_CUTOFF", None, raising=False)
    monkeypatch.setattr(V, "_FREQ_CACHE_SET", None, raising=False)
    if hasattr(V, "invalidate_freq_cache"):
        monkeypatch.setattr(V, "_CUTOFF_CACHE", {"key": None, "val": 5000}, raising=False)
    yield tmp_path
    # 关闭可能已建好的单例连接（tmp_path 清理前）
    for mod in (history, V):
        try:
            if getattr(mod, "_STORE", None) is not None:
                mod._STORE.close()
        except Exception:  # noqa: BLE001
            pass
        mod._STORE = None


@pytest.fixture
def no_network(monkeypatch):
    """拦截所有 IPv4/IPv6 出站连接（测试内网自由，外网一律 ConnectionRefused）。

    引擎 test_connection 等探活接口据此确定性走"网络异常"失败分支——
    不再依赖真实外网/真实 key 状态，也不会因外网抖动让断言随机红。
    """
    real_connect = socket.socket.connect

    def _blocked(sock, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in ("127.0.0.1", "::1", "localhost"):
            return real_connect(sock, address)
        raise OSError("network disabled in tests")

    def _blocked_ex(sock, address):
        host = address[0] if isinstance(address, tuple) else str(address)
        if host in ("127.0.0.1", "::1", "localhost"):
            return real_connect_ex(sock, address)
        return 101  # ENETUNREACH

    real_connect_ex = socket.socket.connect_ex
    monkeypatch.setattr(socket.socket, "connect", _blocked)
    # R20-L9：connect_ex 与 connect 同口径放行回环
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked_ex)
    yield


class FakeClient:
    """可控假客户端：connect 结果、断线触发均可编程。
    兼容 providers.LiveEngine 门面属性（Phase 0 起 controller 走引擎协议）。"""

    provider_id = "qwen_livetranslate"
    display_name = "Fake"
    audio_spec = None  # 由 fixture 注入（避免循环 import providers）

    def __init__(self, *a, **k):
        from qwenlivetranslate.providers.base import AudioSpec, EngineCaps
        self.audio_spec = AudioSpec(16000)
        self.caps = EngineCaps(True, True, "websocket")
        self.session_ready = threading.Event()
        self.session_ready.set()
        self.connected = threading.Event()
        self.connected.set()
        self._closed = threading.Event()
        self.ws = None
        self.on_disconnect = k.get("on_disconnect")
        self.on_error = k.get("on_error") or (lambda m: None)  # 门面错误通道（H1）
        self.connect_results = [True]  # 依次弹出；耗尽用最后一个
        self.close_count = 0
        self.connect_count = 0
        self.pushed = []  # push_audio(pcm) 记录

    def connect(self, timeout=15.0):
        self.connect_count += 1
        idx = min(self.connect_count - 1, len(self.connect_results) - 1)
        return self.connect_results[idx]

    def close(self):
        self.close_count += 1

    def _send(self, obj):
        pass

    def push_audio(self, pcm: bytes):
        self.pushed.append(pcm)

    @staticmethod
    def _eid():
        return "e"

    source = "mic"


class FakeCapture:
    def __init__(self, source="mic", sample_rate=16000):
        self.stopped = 0
        self.sample_rate = sample_rate

    def start(self):
        pass

    def stop(self):
        self.stopped += 1

    def read_chunk(self):
        return b""


@pytest.fixture
def fakes(monkeypatch):
    """打桩 controller 的引擎工厂/capture，返回 (clients, captures) 收集器。

    Phase 0 起 controller 经 providers.build_engine 取引擎——patch
    工厂而非 LiveTranslateClient 类（保证用例走真实工厂包装链）。
    """
    from qwenlivetranslate import controller as CTRL

    clients, captures = [], []

    def mk_engine(cfg, callbacks):
        c = FakeClient(*callbacks[:4], on_disconnect=callbacks[4])
        clients.append(c)
        return c

    def mk_capture(source="mic", sample_rate=16000):
        c = FakeCapture(source, sample_rate)
        captures.append(c)
        return c

    monkeypatch.setattr(CTRL, "build_engine", mk_engine)
    monkeypatch.setattr(CTRL, "AudioCapture", mk_capture)
    return clients, captures
