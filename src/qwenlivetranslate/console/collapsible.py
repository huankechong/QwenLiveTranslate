"""可折叠卡片容器与控制台折叠状态管理（P5：治窗口过长）。

职责：
- CollapsibleCard：QFrame#card 外壳 + 整行可点击折叠头（▶/▼ 箭头 + 组名 + 右侧摘要）
  + 可隐藏 body 容器（可选内部 QScrollArea，最大高默认 480px、仅超限时出现滚动条）。
- 折叠仅作用于容器 body.setVisible(not collapsed)，不触碰组内控件自身显隐标志
  （确保「收起 → 切模式 → 展开」后 _sync_engine_visibility 等逻辑结果完整保留）。
- ConsoleCollapseMixin：三张卡的摘要推导（复用 _key_status 口径）、配置回填与切换写盘。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from .. import settings as st

_INTEGRATED_SHORT = {
    "qwen_livetranslate": "Qwen3.8",
    "gemini_live_translate": "Gemini 4",
    "deepl_voice": "DeepL",
}

_ASR_SHORT = {
    "custom_openai_asr": "OpenAI",
    "custom_gemini_asr": "Gemini",
}

_MT_SHORT = {
    "custom_openai": "OpenAI",
    "custom_anthropic": "Anthropic",
    "custom_gemini": "Gemini",
}

ARROW_COLLAPSED = "▶"
ARROW_EXPANDED = "▼"


class _ElidedLabel(QLabel):
    """右侧摘要标签：完整保留 text()，过长时按可用宽度省略号截断且不撑宽主窗。"""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.PlainText)
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        return QSize(0, super().sizeHint().height())

    def paintEvent(self, event) -> None:
        w = max(0, self.width())
        txt = self.text()
        if w > 0 and txt:
            fm = QFontMetrics(self.font())
            elided = fm.elidedText(txt, Qt.ElideRight, w)
        else:
            elided = ""
        painter = QPainter(self)
        self.style().drawItemText(
            painter, self.rect(), int(self.alignment()),
            self.palette(), self.isEnabled(), elided,
        )


class _HeaderButton(QPushButton):
    """整行可点击折叠头：QPushButton 无文本时默认 sizeHint 忽略子布局高度，
    显式委托给内部 QHBoxLayout，保证箭头/标题/摘要不被裁切。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__("", parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:
        lay = self.layout()
        if lay is not None:
            lay.activate()
            sh = lay.sizeHint()
            return QSize(sh.width(), max(34, sh.height()))
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        lay = self.layout()
        if lay is not None:
            lay.activate()
            msh = lay.minimumSize()
            return QSize(msh.width(), max(34, msh.height()))
        return super().minimumSizeHint()


class _AutoHeightScrollArea(QScrollArea):
    """按内容高度自适应、超过 max_height 时才出现纵向滚动条的 QScrollArea。"""

    def __init__(self, max_height: int = 480, parent: QWidget | None = None):
        super().__init__(parent)
        self._max_height = int(max_height)
        self.setObjectName("collapseScroll")
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setMaximumHeight(self._max_height)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self.viewport().setAutoFillBackground(False)

    def _content_height(self) -> int:
        w = self.widget()
        if w is None:
            return 0
        lay = w.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
            vw = self.viewport().width()
            if vw >= 100 and lay.hasHeightForWidth():
                h = lay.totalHeightForWidth(vw)
            else:
                h = lay.sizeHint().height()
            if h <= 0:
                h = w.sizeHint().height()
        else:
            h = w.sizeHint().height()
        return max(0, h) + self.frameWidth() * 2

    def sizeHint(self) -> QSize:
        sh = super().sizeHint()
        return QSize(sh.width(), min(self._content_height(), self._max_height))

    def minimumSizeHint(self) -> QSize:
        msh = super().minimumSizeHint()
        return QSize(msh.width(), min(self._content_height(), self._max_height))


class CollapsibleCard(QFrame):
    """可折叠卡片：标题整行可点，展开区可选包 _AutoHeightScrollArea。"""

    toggled = Signal(bool)  # True=收起, False=展开

    def __init__(
        self,
        title: str,
        *,
        collapsed: bool = False,
        body_margins: tuple[int, int, int, int] = (16, 8, 16, 12),
        body_spacing: int = 8,
        scroll_max_height: int | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("card")
        self._collapsed = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 整行可点击折叠头（非 checkable，避免吃进全局 QPushButton:checked 高亮框）
        self.header = _HeaderButton()
        self.header.setObjectName("collapseHeader")
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setFocusPolicy(Qt.NoFocus)
        self.header.clicked.connect(self.toggle)

        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(14, 7, 14, 7)
        hl.setSpacing(6)

        self.arrow_label = QLabel(ARROW_EXPANDED)
        self.arrow_label.setObjectName("collapseArrow")
        self.arrow_label.setTextFormat(Qt.PlainText)
        self.arrow_label.setFixedWidth(12)
        self.arrow_label.setAlignment(Qt.AlignCenter)
        self.arrow_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("collapseTitle")
        self.title_label.setTextFormat(Qt.PlainText)
        self.title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.summary_label = _ElidedLabel("")
        self.summary_label.setObjectName("collapseSummary")
        self.summary_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        hl.addWidget(self.arrow_label)
        hl.addWidget(self.title_label)
        hl.addSpacing(4)
        hl.addWidget(self.summary_label, 1)
        outer.addWidget(self.header)

        # 展开容器：仅对本容器调用 setVisible，组内子控件显隐标志保持原样
        self.body = QWidget(self)
        self.body.setObjectName("collapseBody")
        self._scroll: _AutoHeightScrollArea | None = None
        if scroll_max_height is not None:
            wrap = QVBoxLayout(self.body)
            wrap.setContentsMargins(0, 0, 0, 0)
            wrap.setSpacing(0)
            self._scroll = _AutoHeightScrollArea(scroll_max_height, self.body)
            self._scroll_inner = QWidget()
            self._scroll_inner.setObjectName("collapseBody")
            self.body_layout = QVBoxLayout(self._scroll_inner)
            self.body_layout.setContentsMargins(*body_margins)
            self.body_layout.setSpacing(body_spacing)
            self._scroll.setWidget(self._scroll_inner)
            wrap.addWidget(self._scroll)
        else:
            self._scroll_inner = self.body
            self.body_layout = QVBoxLayout(self.body)
            self.body_layout.setContentsMargins(*body_margins)
            self.body_layout.setSpacing(body_spacing)

        outer.addWidget(self.body)
        self.set_collapsed(collapsed, emit=False)

    def is_collapsed(self) -> bool:
        return self._collapsed

    def toggle(self) -> None:
        self.set_collapsed(not self._collapsed, emit=True)

    def set_collapsed(self, collapsed: bool, *, emit: bool = False) -> None:
        collapsed = bool(collapsed)
        changed = collapsed != self._collapsed
        self._collapsed = collapsed
        self.body.setVisible(not collapsed)
        self.arrow_label.setText(ARROW_COLLAPSED if collapsed else ARROW_EXPANDED)
        self.header.setProperty("collapsed", "true" if collapsed else "false")
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)
        self.refresh_content_height()
        if emit and changed:
            self.toggled.emit(collapsed)

    def set_summary(self, text: str) -> None:
        self.summary_label.setText(text)
        self.summary_label.setToolTip(text)

    def summary(self) -> str:
        return self.summary_label.text()

    def refresh_content_height(self) -> None:
        if self._scroll is not None:
            sl = self._scroll_inner.layout()
            if sl is not None:
                sl.invalidate()
                sl.activate()
            self._scroll.updateGeometry()
        bl = self.body.layout()
        if bl is not None:
            bl.invalidate()
            bl.activate()
        self.body.updateGeometry()
        ol = self.layout()
        if ol is not None:
            ol.invalidate()
            ol.activate()
        self.updateGeometry()


def _short_engine_name(pid: str, table: dict[str, str]) -> str:
    if pid in table:
        return table[pid]
    from ..providers import registry as reg
    spec = reg.get(pid)
    return spec.display_name if spec else pid


class ConsoleCollapseMixin:
    """三张可折叠卡的摘要刷新、配置还原与状态持久化。"""

    def _refresh_engine_summary(self) -> None:
        if not hasattr(self, "card_engine"):
            return
        ok, raw = self._key_status()
        if self.cfg.get("engine_mode") == "separated":
            asr_pid = self.cfg.get("asr_provider") or "custom_openai_asr"
            mt_pid = self.cfg.get("mt_provider") or "custom_openai"
            asr_name = _short_engine_name(asr_pid, _ASR_SHORT)
            mt_name = _short_engine_name(mt_pid, _MT_SHORT)
            if ok:
                status = "已配置"
            else:
                sides = [s for s in ("识别", "翻译") if s in raw]
                status = f"缺{'/'.join(sides)}配置" if sides else "未配置"
            self.card_engine.set_summary(f"分离式 · {asr_name}→{mt_name} · {status}")
        else:
            pid = self.cfg.get("provider") or "qwen_livetranslate"
            name = _short_engine_name(pid, _INTEGRATED_SHORT)
            status = "Key 已配置" if ok else "未配置 Key"
            self.card_engine.set_summary(f"一体化 · {name} · {status}")

    def _refresh_apikey_summary(self) -> None:
        if not hasattr(self, "card_apikey"):
            return
        saved = bool((self.cfg.get("api_key") or "").strip())
        self.card_apikey.set_summary("已保存" if saved else "未配置")

    def _refresh_appearance_summary(self) -> None:
        if not hasattr(self, "card_appearance"):
            return
        font_scale = float(self.cfg.get("font_scale", 1.0))
        opacity = float(self.cfg.get("bg_opacity", 0.9))
        self.card_appearance.set_summary(
            f"字号 {font_scale:.1f}x · 不透明度 {opacity:.0%}")

    def _refresh_card_summaries(self) -> None:
        self._refresh_engine_summary()
        self._refresh_apikey_summary()
        self._refresh_appearance_summary()

    def _apply_collapsed_from_cfg(self) -> None:
        """按 cfg.ui_collapsed 静默还原三张卡折叠态（不触发信号与写盘）。"""
        defaults = st.DEFAULTS["ui_collapsed"]
        raw = self.cfg.get("ui_collapsed")
        state = raw if isinstance(raw, dict) else {}
        mapping = (
            ("engine", getattr(self, "card_engine", None)),
            ("apikey", getattr(self, "card_apikey", None)),
            ("appearance", getattr(self, "card_appearance", None)),
        )
        for key, card in mapping:
            if card is None:
                continue
            val = state.get(key)
            collapsed = val if isinstance(val, bool) else defaults[key]
            card.set_collapsed(collapsed, emit=False)

    def _on_card_toggled(self, key: str, collapsed: bool) -> None:
        collapsed = bool(collapsed)

        def _mutate(data: dict) -> bool:
            cur = data.get("ui_collapsed")
            if not isinstance(cur, dict):
                cur = dict(st.DEFAULTS["ui_collapsed"])
            else:
                cur = dict(cur)
            if cur.get(key) is collapsed:
                return False
            cur[key] = collapsed
            data["ui_collapsed"] = cur
            return True

        data, _ = st.mutate(_mutate)
        self.cfg["ui_collapsed"] = dict(data["ui_collapsed"])
        self._sync_window_height()

    def _sync_window_height(self) -> None:
        if not getattr(self, "_ui_ready", False):
            return
        lay = self.layout()
        if lay is not None:
            lay.invalidate()
            lay.activate()
        target_h = max(self.minimumSizeHint().height(), self.sizeHint().height())
        if target_h > 0:
            self.resize(self.width(), target_h)
