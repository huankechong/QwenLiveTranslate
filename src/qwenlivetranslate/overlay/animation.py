"""字幕窗显隐控制与淡入/淡出动画（自 overlay.py 拆分）。"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation


class OverlayAnimationMixin:
    """最小化/关闭按钮动作与可撤销的淡入淡出动画。"""

    def _on_minimize(self):
        self.hide()

    def _on_close_caption(self):
        self.clear_all()
        self.hide()

    def show_caption(self):
        """淡入显示（150ms ease-out）。隐藏动画进行中的反向请求由
        _fade 的 stop 兜底——同属性动画直接 stop 后重设方向即接管。"""
        self._fade_to(1.0)
        self.show()
        self.raise_()

    def fade_out_and_hide(self):
        """淡出隐藏（120ms），完成后才真正 hide()。淡出期间再次 show
        会被 _fade_to 取消动画并恢复——快速来回切换无状态错乱。"""
        self._fade_to(0.0, hide_when_done=True)

    def _fade_to(self, target: float, hide_when_done: bool = False):
        # G-审计 H2：原实现 start(DeleteWhenStopped) 且 finished 不清引用——
        # 动画播完后 Qt 已销毁 C++ 对象，下次 _fade_to 的 stop() 抛
        # RuntimeError（实测复现）。改：不交给 Qt 删，由我们复用一个
        # 动画对象；stop() 前防御对象已被销毁的极端情形。
        if self._fade is not None:
            try:
                self._fade.stop()
            except RuntimeError:
                self._fade = None
        if self._fade is None:
            self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        anim = self._fade
        if getattr(self, "_fade_hide_on", False):
            try:
                anim.finished.disconnect(self._on_fade_out_finished)
            except (RuntimeError, TypeError):
                pass
            self._fade_hide_on = False
        anim.setDuration(150 if target > 0 else 120)
        anim.setStartValue(self.windowOpacity())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        if hide_when_done:
            anim.finished.connect(self._on_fade_out_finished)
            self._fade_hide_on = True
        anim.start()

    def _on_fade_out_finished(self):
        # R21-M1：先清标志再 hide——旧版 finished 直连 self.hide，
        # _fade_hide_on 永不复位，is_fading_out 淡出结束后仍 True
        self._fade_hide_on = False
        self.hide()

    @property
    def caption_hidden(self) -> bool:
        return not self.isVisible()

    @property
    def is_fading_out(self) -> bool:
        """淡出隐藏动画进行中（R20-M5 / R21-M1：必须同时校验动画在跑——
        旧版只看标志，淡出结束后标志未清导致恒 True）。"""
        if not getattr(self, "_fade_hide_on", False):
            return False
        try:
            return self._fade is not None and \
                self._fade.state() == QPropertyAnimation.Running
        except RuntimeError:
            return False
