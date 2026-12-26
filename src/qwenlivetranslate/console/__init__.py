"""图形控制台：来源/语种选择、启停控制、外观实时调节、key 状态提示。

main.py 现在直接启动本控制台；字幕窗由本窗管理。
"""

from __future__ import annotations

import os
import queue
import sys
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from .. import history
from .. import settings as st
from ..controller import SessionController
from ..overlay import CaptionOverlay
from .actions import ConsoleActionsMixin, _HotkeyRelay
from .collapsible import CollapsibleCard, ConsoleCollapseMixin
from .engine_card import ConsoleEngineCardMixin, _EngineTestRelay
from .events import (
    ConsoleEventsMixin,
    SEGMENT_DROPPED_MARK,
    SPEECH_STARTED_MARK,
    SPEECH_STOPPED_MARK,
)
from .theme_sync import ConsoleThemeMixin
from .ui import ConsoleUiMixin, _btn, _lbl, _val_lbl


class Console(
    ConsoleUiMixin,
    ConsoleCollapseMixin,
    ConsoleThemeMixin,
    ConsoleEngineCardMixin,
    ConsoleEventsMixin,
    ConsoleActionsMixin,
    QWidget,
):
    def __init__(self):
        super().__init__()
        self.cfg = st.load()
        self.events: queue.Queue = queue.Queue()
        self.ctrl = SessionController(on_event=self._enqueue)
        # 上次重连时刻（perf_counter）；-inf 保证首次调用不被误节流
        # （perf_counter 原点接近 0 的系统上，0.0 初值会误拦第一次重连）
        self._restart_gate_ms = float("-inf")
        self._restart_pending = False        # 节流窗内已有排队重连
        # 历史入库 + 延迟计时状态
        self._hist_store = history.get_store()
        # 原文配对队列：分离式管线带 utt_id，按 ID 精确配对（G-审计 H6：
        # 旧版纯 FIFO 在 MT 丢句后会让后续原文/译文全部错位入库 + 生词本
        # 释义错配）；一体化引擎不带 ID（utt_id=None），仍走 FIFO。
        # 超过 30s 未消费视为陈旧，宁缺勿错。
        self._pending_srcs: list[dict] = []
        self._speech_t0: float | None = None  # 本句 speech_started 时间戳
        self._latency_ms: int | None = None
        # R19 低-18：分离式并发识别时单槽 t0 会串句——按到达顺序排队，
        # 译文终稿 FIFO 消费（worker 串行出译文，顺序天然对齐）。
        # R20-M3：加 30s 过期 + 上界 16（丢句/空识别不再让队头永久滞留，
        # 后续延迟角标不再整场虚高）
        self._speech_t0_queue: list[float] = []
        # 后台启停线程计数（仅诊断/测试观察用；主线程只发指令不阻塞，G-审计 H3）
        self._ctrl_op_threads: list[threading.Thread] = []
        self._op_lock = threading.Lock()   # R21 低-3：_op_seq/_op_pending 跨线程保护
        self._op_seq = 0
        self._op_pending = 0
        self._ui_ready = False

        self.overlay = CaptionOverlay(self.cfg)
        self.overlay.show()

        self.init_ui()
        self.apply_ui_from_cfg()
        self._apply_theme()
        self.refresh_key_status()
        self._refresh_appearance_summary()
        self._ui_ready = True
        self._sync_window_height()

        # 事件泵：controller 线程 -> Qt 主线程
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._drain)
        self.timer.start(80)

        self._register_hotkeys()

    # ================= 退出 =================
    def closeEvent(self, e):
        # R18-M1：先等在飞的后台启停线程收口（分离式 stop 正在 drain 末句时
        # 直接关窗会丢最后一句入库）；ctrl.stop() 本身幂等（ST_STOPPING 中
        # 也会推进 token，不会忽略）。
        # R19-M5：只等 stop/restart 收尾线程（ctrl-start 可能卡在 15s 握手，
        # 无差别 join 会拖慢关窗 8s）；start 线程由 ctrl.stop() 的 token
        # 作废机制收尾
        for t in list(getattr(self, "_ctrl_op_threads", [])):
            if (t.is_alive() and t is not threading.current_thread()
                    and t.name in ("ctrl-stop", "ctrl-restart")):
                t.join(timeout=8.0)
        self.ctrl.stop()
        # 先停事件泵再最后 drain 一次：关闭时队列里可能有迟到的译文终稿，
        # 不 drain 直接 shutdown 会静默丢最后一句入库（第五轮审计 Bug1）。
        # R19-M5：完全排空（旧版 _drain 每轮上限 50 条，积压时退出丢尾）
        self.timer.stop()
        try:
            while not self.events.empty():
                self._drain()
        except Exception:  # noqa: BLE001
            pass
        self.overlay.close()
        # 历史窗若开着：同步关闭（否则 app 因它存活变僵尸，且 store 已关会崩）
        try:
            from .. import history_view
            if history_view._WIN is not None:
                history_view._WIN.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            history.shutdown()
        except Exception:  # noqa: BLE001
            pass
        # 生词窗同样处理（R14-M1：对照历史窗模式，否则孤儿窗口+连接不关）
        try:
            if getattr(self, "_vocab_win", None) is not None:
                self._vocab_win.close()
        except RuntimeError:
            self._vocab_win = None   # R20-H1：已销毁
        except Exception:  # noqa: BLE001
            pass
        try:
            from .. import vocabulary
            vocabulary.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            import keyboard
            keyboard.unhook_all()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)
    # 应用图标（任务栏/标题栏）：teal→sky 渐变「译」
    try:
        from PySide6.QtGui import QIcon
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            _ico = os.path.join(sys._MEIPASS, "app.ico")  # type: ignore[attr-defined]
        else:
            _root = os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.dirname(os.path.abspath(__file__)))))
            _ico = os.path.join(_root, "app.ico")
            if not os.path.exists(_ico) and hasattr(sys, "_MEIPASS"):
                _ico = os.path.join(sys._MEIPASS, "app.ico")  # type: ignore[attr-defined]
        app.setWindowIcon(QIcon(_ico))
    except Exception:  # noqa: BLE001
        pass
    w = Console()
    w.show()
    sys.exit(app.exec())


__all__ = [
    "Console",
    "CollapsibleCard",
    "main",
    "SPEECH_STARTED_MARK",
    "SPEECH_STOPPED_MARK",
    "SEGMENT_DROPPED_MARK",
    "_HotkeyRelay",
    "_EngineTestRelay",
    "_btn",
    "_lbl",
    "_val_lbl",
]



# ---- R22-M1：门面打桩转发 ----
# 拆包后 mixin 方法读各自子模块 globals；测试 monkeypatch 打在包门面
# （console.X / overlay.X）时若只改门面绑定会静默失效。用 ModuleType 子类
# 拦截门面 __setattr__：同名符号同步写回定义它的子模块，恢复单文件时代
# "patch 门面即生效"的语义。delattr 同理转发。
import sys as _sys
import types as _types


class _FacadeModule(_types.ModuleType):
    """包门面模块：对重导出符号的 setattr/delattr 转发到源子模块。"""

    _forward_map: dict = {}   # name -> [source submodule, ...]

    def __setattr__(self, name, value):
        super().__setattr__(name, value)
        for mod in self._forward_map.get(name, ()):
            setattr(mod, name, value)

    def __delattr__(self, name):
        super().__delattr__(name)
        for mod in self._forward_map.get(name, ()):
            try:
                delattr(mod, name)
            except AttributeError:
                pass


def _install_facade(map_dict):
    mod = _sys.modules[__name__]
    if not isinstance(mod, _FacadeModule):
        mod.__class__ = _FacadeModule
    mod._forward_map = map_dict


_install_facade({
    "SPEECH_STARTED_MARK": [_sys.modules[__name__ + ".events"]],
    "SPEECH_STOPPED_MARK": [_sys.modules[__name__ + ".events"]],
    "SEGMENT_DROPPED_MARK": [_sys.modules[__name__ + ".events"],
                           _sys.modules["qwenlivetranslate.providers.asr.http_batch"]],
    "_HotkeyRelay": [_sys.modules[__name__ + ".actions"]],
    "_EngineTestRelay": [_sys.modules[__name__ + ".engine_card"]],
    "_btn": [_sys.modules[__name__ + ".ui"]],
    "_lbl": [_sys.modules[__name__ + ".ui"]],
    "_val_lbl": [_sys.modules[__name__ + ".ui"]],
    "CollapsibleCard": [_sys.modules[__name__ + ".collapsible"]],
})
