"""悬浮双语字幕窗（连续速录版）。

架构（2026-09-19 定稿，替代逐句 QLabel 堆方案）：
- 原文一个连续块 + 译文一个连续块（QTextBrowser），识别/翻译一句追加一段，
  上下文连续可读；超出固定高度自动滚到最新（滚动条隐藏）
- 窗口与文本块高度恒定（按 max_lines 设置计算）——尺寸永不变化 = 零闪烁
- 流式更新用 QTextCursor 就地替换末段文本，不增删控件 = 零重建
- 文本控件鼠标穿透（WA_TransparentForMouseEvents）→ 整条字幕任意位置可拖动
- 历史与当前句同色同字号（用户要求，无新旧视觉区分）
- 2026-09-19 体验包：display_sentences 段落裁剪（超限删最旧段）；
  窗口位置记忆（拖动松手存 settings）；延迟角标（show_latency）
"""

from __future__ import annotations

from PySide6.QtCore import QPropertyAnimation, Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from .. import theme
from .animation import OverlayAnimationMixin
from .geometry import (
    EDGE_MARGIN,
    FONT_FAMILY,
    GWL_EX_STYLE,
    HTBOTTOM,
    HTBOTTOMLEFT,
    HTBOTTOMRIGHT,
    HTLEFT,
    HTRIGHT,
    HTTOP,
    HTTOPLEFT,
    HTTOPRIGHT,
    MAX_H,
    MAX_W_EXTRA,
    MIN_H,
    MIN_W,
    OverlayGeometryMixin,
    WM_ENTERSIZEMOVE,
    WM_EXITSIZEMOVE,
    WM_NCHITTEST,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    _line_h,
    _set_click_through,
)
from .streaming import OverlayStreamingMixin, _esc


class CaptionOverlay(
    OverlayStreamingMixin,
    OverlayGeometryMixin,
    OverlayAnimationMixin,
    QWidget,
):
    def __init__(self, cfg: dict):
        super().__init__()
        self.cfg = cfg
        self._fade: QPropertyAnimation | None = None  # 显示/隐藏过渡动画
        self._click_through = False
        self._press_pos = None
        self._geo_save_timer = None
        self._size_at_enter = (0, 0)  # WM_ENTERSIZEMOVE 记录，判定缩放 vs 纯移动
        # 流式状态：每块当前句的起始光标位（None=下一段从新起）
        self._src_state = {"start": None, "speaker": None, "html": "", "body": "", "html_open": ""}
        self._trn_state = {"start": None, "html": "", "body": "", "html_open": ""}
        # 延迟角标（show_latency 开时显示）
        self._latency_ms: int | None = None
        # 状态行基底文本（穿透标签由 _refresh_status 单独叠加）
        self._status_base = " "
        self.init_ui()
        self.apply_cfg(cfg)

    # ---------- UI ----------
    def init_ui(self):
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self.frame = QFrame()
        self.frame.setObjectName("captionFrame")
        self.frame.setCursor(Qt.SizeAllCursor)
        root.addWidget(self.frame)

        self.lay = QVBoxLayout(self.frame)
        self.lay.setContentsMargins(18, 8, 18, 8)
        self.lay.setSpacing(4)

        # 顶部小行：左侧延迟角标 + 右侧隐藏/关闭按钮
        top = QHBoxLayout()
        self.lbl_latency = QLabel("")
        self.lbl_latency.setStyleSheet(
            f"color:#8B93A8; font-size:10px; font-family:'{FONT_FAMILY}';"
            f" letter-spacing: 0.3px;"
        )
        self.lbl_latency.setVisible(False)
        top.addWidget(self.lbl_latency)
        top.addStretch(1)
        self.btn_min = QPushButton("—")
        self.btn_min.setFixedSize(22, 22)
        self.btn_min.setToolTip("隐藏字幕（会话保持，Ctrl+Alt+B 显示）")
        self.btn_min.clicked.connect(self._on_minimize)
        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedSize(22, 22)
        self.btn_close.setToolTip("清空并隐藏字幕（会话保持，Ctrl+Alt+B 显示）")
        self.btn_close.clicked.connect(self._on_close_caption)
        for b in (self.btn_min, self.btn_close):
            b.setCursor(Qt.PointingHandCursor)
            b.setStyleSheet(
                f"QPushButton {{ border:none; border-radius:{theme.R_INPUT}px;"
                " background:rgba(255,255,255,0.06); color:#9AA1B2; font-size:12px; }"
                "QPushButton:hover { background:rgba(248,113,113,0.85); color:white; }"
            )
        top.addWidget(self.btn_min)
        top.addWidget(self.btn_close)
        self.lay.addLayout(top)

        # 原文连续块
        self.src_browser = self._make_browser()
        self.lay.addWidget(self.src_browser)
        # 译文连续块
        self.trn_browser = self._make_browser()
        self.lay.addWidget(self.trn_browser)

        self.lbl_status = QLabel(" ")
        self.lbl_status.setTextFormat(Qt.PlainText)  # R19 低-13：断线消息夹 HTML 不渲染
        self.lbl_status.setStyleSheet(
            f"color:#888888; font-size:10px; font-family:'{FONT_FAMILY}';"
        )
        self.lay.addWidget(self.lbl_status)

        screen = self._current_screen_geo()
        w = min(int(self.cfg.get("width", 820)), screen.width() - 80)
        self.resize(w, 200)
        self._restore_or_default_pos(screen)

    def _make_browser(self) -> QTextBrowser:
        b = QTextBrowser()
        b.setFrameShape(QTextBrowser.NoFrame)
        b.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        b.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        b.setReadOnly(True)
        b.setOpenLinks(False)
        b.setUndoRedoEnabled(False)
        b.setTextInteractionFlags(Qt.NoTextInteraction)
        # 鼠标穿透：文字区不抢事件 → 整条字幕可拖动
        b.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        b.viewport().setAttribute(Qt.WA_TransparentForMouseEvents, True)
        b.setStyleSheet("background:transparent; border:none; padding:0; margin:0;")
        return b

    # ---------- 状态 / 清空 / 延迟角标 ----------
    def set_status(self, msg: str):
        # 基底与穿透标签分离：穿透中任何状态更新都不丢「👻穿透中(热键切回)」
        # 提示（原实现直接 setText 会把标签吞掉，用户失去退出指引）
        self._status_base = msg
        self._refresh_status()

    def _refresh_status(self):
        tag = "👻穿透中(热键切回) · " if self._click_through else ""
        self.lbl_status.setText(tag + (self._status_base or " "))

    def clear_all(self):
        self.src_browser.clear()
        self.trn_browser.clear()
        self.src_browser.setProperty("sent_starts", [])
        self.trn_browser.setProperty("sent_starts", [])
        self._src_state = {"start": None, "speaker": None, "html": "", "body": "", "html_open": ""}
        self._trn_state = {"start": None, "html": "", "body": "", "html_open": ""}

    def set_latency(self, ms: int | None):
        self._latency_ms = ms
        self._apply_latency_badge()

    def _apply_latency_badge(self):
        on = bool(self.cfg.get("show_latency"))
        self.lbl_latency.setVisible(on)
        if on:
            ms = self._latency_ms
            if ms is None:
                self.lbl_latency.setText("⚡ —")
            elif ms < 1000:
                self.lbl_latency.setText(f"⚡ {ms} ms")
            else:
                self.lbl_latency.setText(f"⚡ {ms / 1000:.1f} s")


__all__ = [
    "CaptionOverlay",
    "GWL_EX_STYLE",
    "WS_EX_LAYERED",
    "WS_EX_TRANSPARENT",
    "WS_EX_NOACTIVATE",
    "FONT_FAMILY",
    "EDGE_MARGIN",
    "MIN_W",
    "MAX_W_EXTRA",
    "MIN_H",
    "MAX_H",
    "WM_NCHITTEST",
    "WM_ENTERSIZEMOVE",
    "WM_EXITSIZEMOVE",
    "HTLEFT",
    "HTRIGHT",
    "HTTOP",
    "HTTOPLEFT",
    "HTTOPRIGHT",
    "HTBOTTOM",
    "HTBOTTOMLEFT",
    "HTBOTTOMRIGHT",
    "_set_click_through",
    "_esc",
    "_line_h",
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


_geo = _sys.modules[__name__ + ".geometry"]
_stream = _sys.modules[__name__ + ".streaming"]
_install_facade({
    "_set_click_through": [_geo],
    "_line_h": [_geo],
    "_esc": [_stream],
    "EDGE_MARGIN": [_geo],
    "MIN_W": [_geo],
    "MAX_W_EXTRA": [_geo],
    "MIN_H": [_geo],
    "MAX_H": [_geo],
    "FONT_FAMILY": [_geo],
    "GWL_EX_STYLE": [_geo],
    "WS_EX_LAYERED": [_geo],
    "WS_EX_TRANSPARENT": [_geo],
    "WS_EX_NOACTIVATE": [_geo],
    "WM_NCHITTEST": [_geo],
    "WM_ENTERSIZEMOVE": [_geo],
    "WM_EXITSIZEMOVE": [_geo],
    "HTLEFT": [_geo],
    "HTRIGHT": [_geo],
    "HTTOP": [_geo],
    "HTTOPLEFT": [_geo],
    "HTTOPRIGHT": [_geo],
    "HTBOTTOM": [_geo],
    "HTBOTTOMLEFT": [_geo],
    "HTBOTTOMRIGHT": [_geo],
})
